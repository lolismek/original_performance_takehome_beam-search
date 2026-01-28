"""
# Anthropic's Original Performance Engineering Take-home (Release version)

Copyright Anthropic PBC 2026. Permission is granted to modify and use, but not
to publish or redistribute your solutions so it's hard to find spoilers.

# Task

- Optimize the kernel (in KernelBuilder.build_kernel) as much as possible in the
  available time, as measured by test_kernel_cycles on a frozen separate copy
  of the simulator.

Validate your results using `python tests/submission_tests.py` without modifying
anything in the tests/ folder.

We recommend you look through problem.py next.
"""

from collections import defaultdict
import random
import unittest

from problem import (
    Engine,
    DebugInfo,
    SLOT_LIMITS,
    VLEN,
    N_CORES,
    SCRATCH_SIZE,
    Machine,
    Tree,
    Input,
    HASH_STAGES,
    reference_kernel,
    build_mem_image,
    reference_kernel2,
)


class KernelBuilder:
    def __init__(self):
        self.instrs = []
        self.scratch = {}
        self.scratch_debug = {}
        self.scratch_ptr = 0
        self.const_map = {}

    def debug_info(self):
        return DebugInfo(scratch_map=self.scratch_debug)

    def build(self, slots: list[tuple[Engine, tuple]], vliw: bool = False):
        # VLIW packing: combine multiple operations into the same cycle when possible
        # This respects slot limits and data dependencies
        if not vliw:
            # Simple slot packing that just uses one slot per instruction bundle
            instrs = []
            for engine, slot in slots:
                instrs.append({engine: [slot]})
            return instrs

        # VLIW mode: pack instructions respecting dependencies and slot limits
        # Uses online list scheduling - assigns each instruction as we process it
        instrs = []

        # Track which scratch addresses have been written and when
        # addr -> cycle where it was last written
        last_write = {}
        # Track which scratch addresses have been read and when
        # addr -> cycle where it was last read
        last_read = {}
        # Track how many slots of each engine type are used in each cycle
        cycle_usage = defaultdict(lambda: defaultdict(int))

        # For each slot, determine the cycle it will execute on
        slot_assignments = []  # (cycle, engine, slot)

        for engine, slot in slots:
            # Determine reads and writes for this slot
            writes = set()
            reads = set()

            if engine == "alu":
                # (op, dest, a1, a2)
                op, dest, a1, a2 = slot
                writes.add(dest)
                reads.add(a1)
                reads.add(a2)
            elif engine == "load":
                if slot[0] == "load":
                    # (load, dest, addr)
                    _, dest, addr = slot
                    writes.add(dest)
                    reads.add(addr)
                elif slot[0] == "const":
                    # (const, dest, val)
                    _, dest, val = slot
                    writes.add(dest)
            elif engine == "store":
                if slot[0] == "store":
                    # (store, addr, src)
                    _, addr, src = slot
                    reads.add(addr)
                    reads.add(src)
            elif engine == "flow":
                if slot[0] == "select":
                    # (select, dest, cond, a, b)
                    _, dest, cond, a, b = slot
                    writes.add(dest)
                    reads.add(cond)
                    reads.add(a)
                    reads.add(b)
                elif slot[0] == "pause":
                    pass  # No reads/writes
            elif engine == "debug":
                pass  # Debug instructions don't affect scheduling

            # Find earliest cycle based on dependencies:
            # RAW (read-after-write): reads must wait for writes to complete
            # WAW (write-after-write): writes must wait for previous writes to complete
            # WAR (write-after-read): writes must wait for reads to complete
            earliest = 0
            # RAW: reads depend on previous writes
            for r in reads:
                if r in last_write:
                    earliest = max(earliest, last_write[r] + 1)
            # WAW: writes depend on previous writes (must preserve order)
            for w in writes:
                if w in last_write:
                    earliest = max(earliest, last_write[w] + 1)
            # WAR: writes must wait for previous reads to complete
            for w in writes:
                if w in last_read:
                    earliest = max(earliest, last_read[w] + 1)

            # Find a cycle >= earliest where we have room for this operation
            cycle = earliest
            limit = SLOT_LIMITS.get(engine, 1)
            while cycle_usage[cycle][engine] >= limit:
                cycle += 1

            # Assign this slot to the chosen cycle
            cycle_usage[cycle][engine] += 1
            slot_assignments.append((cycle, engine, slot))

            # Update last_write and last_read using the ACTUAL assigned cycle
            for w in writes:
                last_write[w] = cycle
            for r in reads:
                last_read[r] = cycle

        # Now group by assigned cycle and build bundles
        cycle_slots = defaultdict(list)
        for cycle, engine, slot in slot_assignments:
            cycle_slots[cycle].append((engine, slot))

        # Build instruction bundles
        max_cycle = max(cycle_slots.keys()) if cycle_slots else -1
        for cycle in range(max_cycle + 1):
            if cycle in cycle_slots:
                bundle = defaultdict(list)
                for engine, slot in cycle_slots[cycle]:
                    bundle[engine].append(slot)
                instrs.append(dict(bundle))

        return instrs

    def add(self, engine, slot):
        self.instrs.append({engine: [slot]})

    def alloc_scratch(self, name=None, length=1):
        addr = self.scratch_ptr
        if name is not None:
            self.scratch[name] = addr
            self.scratch_debug[addr] = (name, length)
        self.scratch_ptr += length
        assert self.scratch_ptr <= SCRATCH_SIZE, "Out of scratch space"
        return addr

    def scratch_const(self, val, name=None):
        if val not in self.const_map:
            addr = self.alloc_scratch(name)
            self.add("load", ("const", addr, val))
            self.const_map[val] = addr
        return self.const_map[val]

    def build_hash(self, val_hash_addr, tmp1, tmp2, round, i):
        slots = []

        for hi, (op1, val1, op2, op3, val3) in enumerate(HASH_STAGES):
            slots.append(("alu", (op1, tmp1, val_hash_addr, self.scratch_const(val1))))
            slots.append(("alu", (op3, tmp2, val_hash_addr, self.scratch_const(val3))))
            slots.append(("alu", (op2, val_hash_addr, tmp1, tmp2)))
            slots.append(("debug", ("compare", val_hash_addr, (round, i, "hash_stage", hi))))

        return slots

    def build_hash_vec(self, val_hash_addr, tmp1, tmp2, round, base_i, hash_vecs):
        """Vector version of build_hash - processes VLEN elements at once.
        hash_vecs is a list of (val1_vec, val3_vec) pre-allocated vectors for each stage."""
        slots = []

        for hi, (op1, val1, op2, op3, val3) in enumerate(HASH_STAGES):
            val1_vec, val3_vec = hash_vecs[hi]
            # Vector operations using pre-broadcast constants
            slots.append(("valu", (op1, tmp1, val_hash_addr, val1_vec)))
            slots.append(("valu", (op3, tmp2, val_hash_addr, val3_vec)))
            slots.append(("valu", (op2, val_hash_addr, tmp1, tmp2)))
            # Debug for each element
            slots.append(("debug", ("vcompare", val_hash_addr, tuple((round, base_i + vi, "hash_stage", hi) for vi in range(VLEN)))))

        return slots

    def build_kernel(
        self, forest_height: int, n_nodes: int, batch_size: int, rounds: int
    ):
        """
        Like reference_kernel2 but building actual instructions.

        OPTIMIZATION: SIMD vectorization
        - Process VLEN (8) batch elements at once using vector operations
        - Uses vload/vstore for contiguous data (indices and values arrays)
        - Falls back to scalar loads for node_val (non-contiguous access via indices)
        - Reduces total iterations by factor of VLEN
        """
        # Vector temporaries (size VLEN)
        tmp1 = self.alloc_scratch("tmp1", VLEN)
        tmp2 = self.alloc_scratch("tmp2", VLEN)
        tmp3 = self.alloc_scratch("tmp3", VLEN)
        # Scalar temporary
        tmp_scalar = self.alloc_scratch("tmp_scalar")

        # Scratch space addresses
        init_vars = [
            "rounds",
            "n_nodes",
            "batch_size",
            "forest_height",
            "forest_values_p",
            "inp_indices_p",
            "inp_values_p",
        ]
        for v in init_vars:
            self.alloc_scratch(v, 1)
        for i, v in enumerate(init_vars):
            self.add("load", ("const", tmp_scalar, i))
            self.add("load", ("load", self.scratch[v], tmp_scalar))

        zero_const = self.scratch_const(0)
        one_const = self.scratch_const(1)
        two_const = self.scratch_const(2)

        # Vector constants
        zero_vec = self.alloc_scratch("zero_vec", VLEN)
        one_vec = self.alloc_scratch("one_vec", VLEN)
        two_vec = self.alloc_scratch("two_vec", VLEN)
        n_nodes_vec = self.alloc_scratch("n_nodes_vec", VLEN)
        self.add("valu", ("vbroadcast", zero_vec, zero_const))
        self.add("valu", ("vbroadcast", one_vec, one_const))
        self.add("valu", ("vbroadcast", two_vec, two_const))
        self.add("valu", ("vbroadcast", n_nodes_vec, self.scratch["n_nodes"]))

        # Pre-allocate and broadcast hash constants for vectorized hash
        hash_vecs = []
        for hi, (op1, val1, op2, op3, val3) in enumerate(HASH_STAGES):
            val1_vec = self.alloc_scratch(f"hash_val1_{hi}", VLEN)
            val3_vec = self.alloc_scratch(f"hash_val3_{hi}", VLEN)
            val1_const = self.scratch_const(val1)
            val3_const = self.scratch_const(val3)
            self.add("valu", ("vbroadcast", val1_vec, val1_const))
            self.add("valu", ("vbroadcast", val3_vec, val3_const))
            hash_vecs.append((val1_vec, val3_vec))

        # Pause instructions are matched up with yield statements in the reference
        # kernel to let you debug at intermediate steps. The testing harness in this
        # file requires these match up to the reference kernel's yields, but the
        # submission harness ignores them.
        self.add("flow", ("pause",))
        # Any debug engine instruction is ignored by the submission simulator
        self.add("debug", ("comment", "Starting loop"))

        body = []  # array of slots

        # Vector scratch registers
        tmp_idx = self.alloc_scratch("tmp_idx", VLEN)
        tmp_val = self.alloc_scratch("tmp_val", VLEN)
        tmp_node_val = self.alloc_scratch("tmp_node_val", VLEN)
        tmp_addr = self.alloc_scratch("tmp_addr")  # Scalar for base address

        for round in range(rounds):
            # Process VLEN elements at a time
            for base_i in range(0, batch_size, VLEN):
                base_i_const = self.scratch_const(base_i)

                # idx[0:VLEN] = mem[inp_indices_p + base_i : inp_indices_p + base_i + VLEN]
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_indices_p"], base_i_const)))
                body.append(("load", ("vload", tmp_idx, tmp_addr)))
                for vi in range(VLEN):
                    body.append(("debug", ("compare", tmp_idx + vi, (round, base_i + vi, "idx"))))

                # val[0:VLEN] = mem[inp_values_p + base_i : inp_values_p + base_i + VLEN]
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_values_p"], base_i_const)))
                body.append(("load", ("vload", tmp_val, tmp_addr)))
                for vi in range(VLEN):
                    body.append(("debug", ("compare", tmp_val + vi, (round, base_i + vi, "val"))))

                # node_val[vi] = mem[forest_values_p + idx[vi]] - gather operation (scalar loads)
                for vi in range(VLEN):
                    body.append(("alu", ("+", tmp_addr, self.scratch["forest_values_p"], tmp_idx + vi)))
                    body.append(("load", ("load", tmp_node_val + vi, tmp_addr)))
                    body.append(("debug", ("compare", tmp_node_val + vi, (round, base_i + vi, "node_val"))))

                # val = myhash(val ^ node_val)
                body.append(("valu", ("^", tmp_val, tmp_val, tmp_node_val)))
                body.extend(self.build_hash_vec(tmp_val, tmp1, tmp2, round, base_i, hash_vecs))
                for vi in range(VLEN):
                    body.append(("debug", ("compare", tmp_val + vi, (round, base_i + vi, "hashed_val"))))

                # idx = 2*idx + (1 if val % 2 == 0 else 2)
                body.append(("valu", ("%", tmp1, tmp_val, two_vec)))
                body.append(("valu", ("==", tmp1, tmp1, zero_vec)))
                body.append(("flow", ("vselect", tmp3, tmp1, one_vec, two_vec)))
                body.append(("valu", ("*", tmp_idx, tmp_idx, two_vec)))
                body.append(("valu", ("+", tmp_idx, tmp_idx, tmp3)))
                for vi in range(VLEN):
                    body.append(("debug", ("compare", tmp_idx + vi, (round, base_i + vi, "next_idx"))))

                # idx = 0 if idx >= n_nodes else idx
                body.append(("valu", ("<", tmp1, tmp_idx, n_nodes_vec)))
                body.append(("flow", ("vselect", tmp_idx, tmp1, tmp_idx, zero_vec)))
                for vi in range(VLEN):
                    body.append(("debug", ("compare", tmp_idx + vi, (round, base_i + vi, "wrapped_idx"))))

                # mem[inp_indices_p + base_i : ...] = idx (vector store)
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_indices_p"], base_i_const)))
                body.append(("store", ("vstore", tmp_addr, tmp_idx)))

                # mem[inp_values_p + base_i : ...] = val (vector store)
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_values_p"], base_i_const)))
                body.append(("store", ("vstore", tmp_addr, tmp_val)))

        body_instrs = self.build(body, vliw=False)
        self.instrs.extend(body_instrs)
        # Required to match with the yield in reference_kernel2
        self.instrs.append({"flow": [("pause",)]})

BASELINE = 147734

def do_kernel_test(
    forest_height: int,
    rounds: int,
    batch_size: int,
    seed: int = 123,
    trace: bool = False,
    prints: bool = False,
):
    print(f"{forest_height=}, {rounds=}, {batch_size=}")
    random.seed(seed)
    forest = Tree.generate(forest_height)
    inp = Input.generate(forest, batch_size, rounds)
    mem = build_mem_image(forest, inp)

    kb = KernelBuilder()
    kb.build_kernel(forest.height, len(forest.values), len(inp.indices), rounds)
    # print(kb.instrs)

    value_trace = {}
    machine = Machine(
        mem,
        kb.instrs,
        kb.debug_info(),
        n_cores=N_CORES,
        value_trace=value_trace,
        trace=trace,
    )
    machine.prints = prints
    for i, ref_mem in enumerate(reference_kernel2(mem, value_trace)):
        machine.run()
        inp_values_p = ref_mem[6]
        if prints:
            print(machine.mem[inp_values_p : inp_values_p + len(inp.values)])
            print(ref_mem[inp_values_p : inp_values_p + len(inp.values)])
        assert (
            machine.mem[inp_values_p : inp_values_p + len(inp.values)]
            == ref_mem[inp_values_p : inp_values_p + len(inp.values)]
        ), f"Incorrect result on round {i}"
        inp_indices_p = ref_mem[5]
        if prints:
            print(machine.mem[inp_indices_p : inp_indices_p + len(inp.indices)])
            print(ref_mem[inp_indices_p : inp_indices_p + len(inp.indices)])
        # Updating these in memory isn't required, but you can enable this check for debugging
        # assert machine.mem[inp_indices_p:inp_indices_p+len(inp.indices)] == ref_mem[inp_indices_p:inp_indices_p+len(inp.indices)]

    print("CYCLES: ", machine.cycle)
    print("Speedup over baseline: ", BASELINE / machine.cycle)
    return machine.cycle


class Tests(unittest.TestCase):
    def test_ref_kernels(self):
        """
        Test the reference kernels against each other
        """
        random.seed(123)
        for i in range(10):
            f = Tree.generate(4)
            inp = Input.generate(f, 10, 6)
            mem = build_mem_image(f, inp)
            reference_kernel(f, inp)
            for _ in reference_kernel2(mem, {}):
                pass
            assert inp.indices == mem[mem[5] : mem[5] + len(inp.indices)]
            assert inp.values == mem[mem[6] : mem[6] + len(inp.values)]

    def test_kernel_trace(self):
        # Full-scale example for performance testing
        do_kernel_test(10, 16, 256, trace=True, prints=False)

    # Passing this test is not required for submission, see submission_tests.py for the actual correctness test
    # You can uncomment this if you think it might help you debug
    # def test_kernel_correctness(self):
    #     for batch in range(1, 3):
    #         for forest_height in range(3):
    #             do_kernel_test(
    #                 forest_height + 2, forest_height + 4, batch * 16 * VLEN * N_CORES
    #             )

    def test_kernel_cycles(self):
        do_kernel_test(10, 16, 256)


# To run all the tests:
#    python perf_takehome.py
# To run a specific test:
#    python perf_takehome.py Tests.test_kernel_cycles
# To view a hot-reloading trace of all the instructions:  **Recommended debug loop**
# NOTE: The trace hot-reloading only works in Chrome. In the worst case if things aren't working, drag trace.json onto https://ui.perfetto.dev/
#    python perf_takehome.py Tests.test_kernel_trace
# Then run `python watch_trace.py` in another tab, it'll open a browser tab, then click "Open Perfetto"
# You can then keep that open and re-run the test to see a new trace.

# To run the proper checks to see which thresholds you pass:
#    python tests/submission_tests.py

if __name__ == "__main__":
    unittest.main()
