# Beam Search Experiment — Results (One Generation)

## What ran

The beam search ran for **one generation only**. The run stopped before:
- measuring and pruning to a top-3 beam,
- updating `state.json` (it remained at `generation: 0`),
- and starting generation 1.

So only **Generation 0** has real candidate results. Slots `p1_*` and `p2_*` exist on disk but match baseline; they were either prepared for gen 1 and never improved, or never received agent edits.

---

## Parameters (from BEAM_SEARCH_PLAN.md)

| Parameter       | Value | Description                          |
|-----------------|-------|--------------------------------------|
| Beam width (K)  | 3     | Top solutions kept per generation    |
| Branching (N)   | 5     | Improvement attempts per parent      |
| Parallel slots  | 15    | 3 parents × 5 improvements           |

- **Gen 0:** 1 parent (baseline) → 5 attempts → slots `p0_i0` … `p0_i4`.
- **Gen 1 (not run):** 3 parents × 5 → 15 slots `p0_i0`…`p0_i4`, `p1_i0`…`p1_i4`, `p2_i0`…`p2_i4`.

---

## State at experiment end

**`beam_search/state.json`** (unchanged):

- `generation`: 0  
- `baseline_cycles`: 147,734  
- `best_ever`: baseline  
- `current_beam`: `[gen0_baseline]`  
- `lineage`: `{"gen0_baseline": []}`  

---

## Beam search results table

Cycle counts and correctness come from:

`python tests/submission_tests.py` with each `beam_search/workspace/<slot>/perf_takehome.py` used as the kernel (via temporary substitution into the project root so the frozen `tests/` sees it). **Correctness: OK** = no "Incorrect output values" from the frozen simulator.

To re-run: `python run_beam_results.py` (temporarily swaps each workspace’s `perf_takehome.py` into the root, runs the submission tests, then restores).

### All 15 slots (at a glance)

| Slot   | Cycles  | Correct | Notes |
|--------|---------|---------|-------|
| p0_i0  | 25,677  | OK      | SIMD vectorization — **best** |
| p0_i1  | 147,734 | OK      | No change (baseline) |
| p0_i2  | 123,158 | OK      | Hash-only VLIW |
| p0_i3  | 110,871 | OK      | Full VLIW packing |
| p0_i4  | 114,966 | OK      | VLIW via build_packed |
| p1_i0  | 147,734 | OK      | Gen 1 slot, baseline |
| p1_i1  | 147,734 | OK      | Gen 1 slot, baseline |
| p1_i2  | 147,734 | OK      | Gen 1 slot, baseline |
| p1_i3  | 147,734 | OK      | Gen 1 slot, baseline |
| p1_i4  | 147,734 | OK      | Gen 1 slot, baseline |
| p2_i0  | 147,734 | OK      | Gen 1 slot, baseline |
| p2_i1  | 147,734 | OK      | Gen 1 slot, baseline |
| p2_i2  | 147,734 | OK      | Gen 1 slot, baseline |
| p2_i3  | 147,734 | OK      | Gen 1 slot, baseline |
| p2_i4  | 147,734 | OK      | Gen 1 slot, baseline |

---

### Generation 0 — 5 candidates from baseline (detail)

| Slot   | Cycles  | Correct | Speedup vs baseline | Optimization (inferred from code) |
|--------|---------|---------|----------------------|------------------------------------|
| **p0_i0** | **25,677** | OK | **5.75×** | **SIMD vectorization:** process VLEN (8) elements at a time; vload/vstore for indices/values; `build_hash_vec` with pre-broadcast hash constants; vector ALU/flow. |
| p0_i1 | 147,734 | OK | 1.0× | None — same as baseline (simple `build()`, scalar `build_kernel`). |
| p0_i2 | 123,158 | OK | 1.20× | **Hash-only VLIW:** `build_hash_vliw` packs two independent ALU ops per hash stage (3→2 cycles/stage). |
| p0_i3 | 110,871 | OK | 1.33× | **Full VLIW packing:** `build(body, vliw=True)` over whole loop body; online list scheduling, dependency- and slot-aware. |
| p0_i4 | 114,966 | OK | 1.28× | **VLIW via `build_packed`:** custom greedy packer over the body; respects dependencies and slot limits. |

Best in gen 0: **p0_i0** (25,677), then **p0_i3** (110,871), **p0_i4** (114,966), **p0_i2** (123,158). **p0_i1** is no change.

### Slots prepared for Generation 1 (not run)

| Slot   | Cycles  | Correct | Notes |
|--------|---------|---------|-------|
| p1_i0 | 147,734 | OK | Baseline-equivalent; likely placeholder or unmodified parent. |
| p1_i1 | 147,734 | OK | Same. |
| p1_i2 | 147,734 | OK | Same. |
| p1_i3 | 147,734 | OK | Same. |
| p1_i4 | 147,734 | OK | Same. |
| p2_i0 | 147,734 | OK | Same. |
| p2_i1 | 147,734 | OK | Same. |
| p2_i2 | 147,734 | OK | Same. |
| p2_i3 | 147,734 | OK | Same. |
| p2_i4 | 147,734 | OK | Same. |

All `p1_*` and `p2_*` kernels match the baseline structure and cycle count. Gen 1 never advanced, so these were never improved by the planned “one improvement per parent” agents.

---

## If generation 0 had been pruned (K=3)

From the table, the top 3 by cycles would be:

| Rank | Slot  | Cycles  | Optimization |
|------|-------|---------|--------------|
| 1    | p0_i0 | 25,677  | SIMD vectorization |
| 2    | p0_i3 | 110,871 | Full VLIW packing |
| 3    | p0_i4 | 114,966 | VLIW via `build_packed` |

So the beam would have been: **p0_i0, p0_i3, p0_i4**. p0_i2 and p0_i1 would be dropped.

---

## Reference targets (from README / CLAUDE.md)

| Target        | Cycles | Note |
|---------------|--------|------|
| Baseline      | 147,734 | This repo’s starting point. |
| Updated start | 18,532 | 2‑hour take-home starter. |
| Beat to impress | 1,487 | Opus 4.5, 11.5 h harness. |
| Best Opus 4.5 | 1,363 | Improved harness. |

Best from this run: **25,677** (p0_i0). That is ~5.75× over baseline. It is **still worse than** the 18,532 "updated start" (that starter has ~1.4× fewer cycles), and far from the 1,487 / 1,363 targets.

---

## Why are these numbers still so high? (Measurements are correct)

The cycle counts were re-checked: baseline = 147,734, p0_i0 = 25,677 (5.75× speedup). They are **correct**.

The gap vs 1,363–1,487 exists because:

1. **Only one generation ran.** Each agent applied **one** improvement. The 1,363–1,487 results come from **many** optimizations stacked over hours (better batching, loop restructuring, VLIW, etc.).
2. **Best here is not even at the 2h starter.** The README says the 2-hour take-home *started* at **18,532** cycles. Our best (25,677) is ~1.4× *more* cycles than that—so we are below the hand-crafted starter.
3. **To reach ~1,500 cycles** you need on the order of **100× over baseline**; that takes many stacked ideas (better SIMD, less overhead, smarter control flow), not a single "one improvement" step.

So: the beam's gains (e.g. p0_i0's 5.75×) are **real**, but **early-stage**. Getting to 1,363–1,487 would require more generations and deeper optimization.

---

## Files and layout

- **`beam_search/state.json`** — Coordinator state; still at gen 0.
- **`beam_search/workspace/`** — 15 slots; only `p0_i0`…`p0_i4` contain gen‑0 variants.
- **`beam_search/archive/`** — Not present; pruning/archiving did not run.
- **`beam_search/log.txt`** — Not present.

---

## Summary

| Metric | Value |
|--------|-------|
| Generations completed | 1 (Gen 0 only) |
| Candidates with real improvements | 4 of 5 in `p0_*` |
| Best cycles | **25,677** (p0_i0, SIMD) |
| Best speedup vs baseline | **5.75×** |
| Slots at baseline | 11 (p0_i1 + all p1_*, p2_*) |

The experiment ended after one generation (e.g. token limit). The best kernel in the workspace is **p0_i0** (25,677 cycles, SIMD vectorization).
