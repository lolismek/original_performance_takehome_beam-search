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
        # Simple slot packing that just uses one slot per instruction bundle
        instrs = []
        for engine, slot in slots:
            instrs.append({engine: [slot]})
        return instrs

    def build_packed(self, slots: list[tuple[str, tuple]]):
        """
        Pack operations into VLIW bundles respecting slot limits and dependencies.
        Uses efficient list scheduling with ready queue.
        """
        def get_dest(engine, slot):
            """Get destination scratch address(es) for a slot"""
            if engine == "debug":
                return []
            if engine == "alu":
                return [slot[1]]  # (op, dest, a1, a2)
            if engine == "valu":
                if slot[0] == "vbroadcast":
                    return list(range(slot[1], slot[1] + VLEN))
                return list(range(slot[1], slot[1] + VLEN))
            if engine == "load":
                if slot[0] in ("load", "const"):
                    return [slot[1]]
                if slot[0] == "vload":
                    return list(range(slot[1], slot[1] + VLEN))
                if slot[0] == "load_offset":
                    return [slot[1] + slot[3]]
            if engine == "store":
                return []  # stores don't write to scratch
            if engine == "flow":
                if slot[0] in ("select", "add_imm", "coreid"):
                    return [slot[1]]
                if slot[0] == "vselect":
                    return list(range(slot[1], slot[1] + VLEN))
            return []

        def get_reads(engine, slot):
            """Get source scratch addresses read by a slot"""
            if engine == "debug":
                if slot[0] == "compare":
                    return [slot[1]]
                if slot[0] == "vcompare":
                    return list(range(slot[1], slot[1] + VLEN))
                return []
            if engine == "alu":
                return [slot[2], slot[3]]  # (op, dest, a1, a2)
            if engine == "valu":
                if slot[0] == "vbroadcast":
                    return [slot[2]]  # scalar source
                if slot[0] == "multiply_add":
                    result = []
                    for base in [slot[2], slot[3], slot[4]]:
                        result.extend(range(base, base + VLEN))
                    return result
                result = []
                for base in [slot[2], slot[3]]:
                    result.extend(range(base, base + VLEN))
                return result
            if engine == "load":
                if slot[0] == "load":
                    return [slot[2]]  # (load, dest, addr)
                if slot[0] == "vload":
                    return [slot[2]]  # scalar addr
                if slot[0] == "load_offset":
                    return [slot[2] + slot[3]]
                return []  # const has no reads
            if engine == "store":
                if slot[0] == "store":
                    return [slot[1], slot[2]]  # (store, addr, src)
                if slot[0] == "vstore":
                    return [slot[1]] + list(range(slot[2], slot[2] + VLEN))
                return []
            if engine == "flow":
                if slot[0] == "select":
                    return [slot[2], slot[3], slot[4]]  # (select, dest, cond, a, b)
                if slot[0] == "vselect":
                    result = []
                    for base in [slot[2], slot[3], slot[4]]:
                        result.extend(range(base, base + VLEN))
                    return result
                if slot[0] == "add_imm":
                    return [slot[2]]  # (add_imm, dest, a, imm)
                if slot[0] in ("cond_jump", "cond_jump_rel"):
                    return [slot[1]]
                if slot[0] == "jump_indirect":
                    return [slot[1]]
                if slot[0] == "trace_write":
                    return [slot[1]]
            return []

        n = len(slots)
        # Compute earliest cycle each instruction can run (based on dependencies)
        earliest_cycle = [0] * n
        last_writer = {}  # addr -> (slot_idx, cycle)
        last_reader = {}  # addr -> (slot_idx, cycle) - for WAR dependencies

        for i, (engine, slot) in enumerate(slots):
            min_cycle = 0
            # Check read-after-write (RAW) dependencies - must wait until after writer completes
            for addr in get_reads(engine, slot):
                if addr in last_writer:
                    writer_idx, writer_cycle = last_writer[addr]
                    min_cycle = max(min_cycle, writer_cycle + 1)
            # Check write-after-write (WAW) and write-after-read (WAR) dependencies
            dests = get_dest(engine, slot)
            for addr in dests:
                if addr in last_writer:
                    writer_idx, writer_cycle = last_writer[addr]
                    min_cycle = max(min_cycle, writer_cycle + 1)
                if addr in last_reader:
                    reader_idx, reader_cycle = last_reader[addr]
                    min_cycle = max(min_cycle, reader_cycle + 1)
            earliest_cycle[i] = min_cycle
            # Update last_writer for our destinations
            for addr in dests:
                last_writer[addr] = (i, min_cycle)
            # Update last_reader for our reads
            for addr in get_reads(engine, slot):
                last_reader[addr] = (i, min_cycle)

        # Group slots by their earliest cycle
        from collections import defaultdict
        cycle_slots = defaultdict(list)
        for i, (engine, slot) in enumerate(slots):
            cycle_slots[earliest_cycle[i]].append((i, engine, slot))

        # Build bundles respecting slot limits
        instrs = []
        max_cycle = max(earliest_cycle) if earliest_cycle else 0
        pending = []  # slots that couldn't fit in their earliest cycle

        for cycle in range(max_cycle + 1):
            bundle = defaultdict(list)
            slot_counts = defaultdict(int)
            new_pending = []

            # Try to schedule pending slots first (they have earlier priority)
            for (i, engine, slot) in pending + cycle_slots[cycle]:
                limit = SLOT_LIMITS.get(engine, 1)
                if slot_counts[engine] < limit:
                    bundle[engine].append(slot)
                    slot_counts[engine] += 1
                else:
                    new_pending.append((i, engine, slot))

            pending = new_pending
            if bundle:
                instrs.append(dict(bundle))

        # Handle any remaining pending slots
        while pending:
            bundle = defaultdict(list)
            slot_counts = defaultdict(int)
            new_pending = []
            for (i, engine, slot) in pending:
                limit = SLOT_LIMITS.get(engine, 1)
                if slot_counts[engine] < limit:
                    bundle[engine].append(slot)
                    slot_counts[engine] += 1
                else:
                    new_pending.append((i, engine, slot))
            pending = new_pending
            if bundle:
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

    def build_kernel(
        self, forest_height: int, n_nodes: int, batch_size: int, rounds: int
    ):
        """
        Like reference_kernel2 but building actual instructions.
        Scalar implementation using only scalar ALU and load/store.

        OPTIMIZATION: Implemented VLIW instruction packing. Instead of emitting
        one operation per cycle, we now pack multiple independent operations into
        the same instruction bundle, respecting the slot limits (12 ALU, 6 VALU,
        2 loads, 2 stores, 1 flow). This is done in build_packed() which greedily
        packs slots into bundles while respecting dependencies and slot limits.
        """
        tmp1 = self.alloc_scratch("tmp1")
        tmp2 = self.alloc_scratch("tmp2")
        tmp3 = self.alloc_scratch("tmp3")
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
            self.add("load", ("const", tmp1, i))
            self.add("load", ("load", self.scratch[v], tmp1))

        zero_const = self.scratch_const(0)
        one_const = self.scratch_const(1)
        two_const = self.scratch_const(2)

        # Pause instructions are matched up with yield statements in the reference
        # kernel to let you debug at intermediate steps. The testing harness in this
        # file requires these match up to the reference kernel's yields, but the
        # submission harness ignores them.
        self.add("flow", ("pause",))
        # Any debug engine instruction is ignored by the submission simulator
        self.add("debug", ("comment", "Starting loop"))

        body = []  # array of slots

        # Scalar scratch registers
        tmp_idx = self.alloc_scratch("tmp_idx")
        tmp_val = self.alloc_scratch("tmp_val")
        tmp_node_val = self.alloc_scratch("tmp_node_val")
        tmp_addr = self.alloc_scratch("tmp_addr")

        for round in range(rounds):
            for i in range(batch_size):
                i_const = self.scratch_const(i)
                # idx = mem[inp_indices_p + i]
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_indices_p"], i_const)))
                body.append(("load", ("load", tmp_idx, tmp_addr)))
                body.append(("debug", ("compare", tmp_idx, (round, i, "idx"))))
                # val = mem[inp_values_p + i]
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_values_p"], i_const)))
                body.append(("load", ("load", tmp_val, tmp_addr)))
                body.append(("debug", ("compare", tmp_val, (round, i, "val"))))
                # node_val = mem[forest_values_p + idx]
                body.append(("alu", ("+", tmp_addr, self.scratch["forest_values_p"], tmp_idx)))
                body.append(("load", ("load", tmp_node_val, tmp_addr)))
                body.append(("debug", ("compare", tmp_node_val, (round, i, "node_val"))))
                # val = myhash(val ^ node_val)
                body.append(("alu", ("^", tmp_val, tmp_val, tmp_node_val)))
                body.extend(self.build_hash(tmp_val, tmp1, tmp2, round, i))
                body.append(("debug", ("compare", tmp_val, (round, i, "hashed_val"))))
                # idx = 2*idx + (1 if val % 2 == 0 else 2)
                body.append(("alu", ("%", tmp1, tmp_val, two_const)))
                body.append(("alu", ("==", tmp1, tmp1, zero_const)))
                body.append(("flow", ("select", tmp3, tmp1, one_const, two_const)))
                body.append(("alu", ("*", tmp_idx, tmp_idx, two_const)))
                body.append(("alu", ("+", tmp_idx, tmp_idx, tmp3)))
                body.append(("debug", ("compare", tmp_idx, (round, i, "next_idx"))))
                # idx = 0 if idx >= n_nodes else idx
                body.append(("alu", ("<", tmp1, tmp_idx, self.scratch["n_nodes"])))
                body.append(("flow", ("select", tmp_idx, tmp1, tmp_idx, zero_const)))
                body.append(("debug", ("compare", tmp_idx, (round, i, "wrapped_idx"))))
                # mem[inp_indices_p + i] = idx
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_indices_p"], i_const)))
                body.append(("store", ("store", tmp_addr, tmp_idx)))
                # mem[inp_values_p + i] = val
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_values_p"], i_const)))
                body.append(("store", ("store", tmp_addr, tmp_val)))

        body_instrs = self.build_packed(body)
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
