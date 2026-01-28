Here’s a **clean, structured, readable Markdown version** of your document, preserving all technical content while making it skimmable and implementation-ready.

---

# Beam Search Optimization Pipeline Plan

## Overview

Implement a **beam search over the optimization space** for `perf_takehome.py`.

* Each branch applies **ONE specific optimization**
* Measure cycle count
* Keep the **top K** solutions per generation

This enables structured exploration while maintaining diversity and performance focus.

---

## Core Parameters

| Parameter            | Value | Description                           |
| -------------------- | ----- | ------------------------------------- |
| Beam width (K)       | 3     | Top solutions retained per generation |
| Branching factor (N) | 5     | Improvements attempted per parent     |
| Parallel slots       | 15    | `3 parents × 5 improvements`          |

---

## Directory Structure

```
beam_search/
├── workspace/
│   ├── p0_i0/    # Parent 0, Improvement 0
│   ├── p0_i1/
│   ├── p0_i2/
│   ├── p0_i3/
│   ├── p0_i4/
│   ├── p1_i0/
│   ├── p1_i1/
│   ├── p1_i2/
│   ├── p1_i3/
│   ├── p1_i4/
│   ├── p2_i0/
│   ├── p2_i1/
│   ├── p2_i2/
│   ├── p2_i3/
│   └── p2_i4/    # 15 total slots
│
├── archive/
│   ├── gen_0_best_0/
│   ├── gen_0_best_1/
│   └── ...
│
├── state.json    # Beam search state (coordinator only)
└── log.txt       # Human-readable progress log
```

---

## State Tracking (`state.json`)

```json
{
  "generation": 2,
  "baseline_cycles": 147734,
  "best_ever": {
    "cycles": 45000,
    "generation": 1,
    "path": "archive/gen_1_best_0"
  },
  "current_beam": [
    {
      "id": "gen1_c0",
      "cycles": 45000,
      "parent": "gen0_c2",
      "description": "Packed independent hash ops into same instruction bundle",
      "path": "archive/gen_1_best_0"
    },
    {
      "id": "gen1_c3",
      "cycles": 52000,
      "parent": "gen0_c0",
      "description": "Vectorized batch loading with vload for 8 walkers",
      "path": "archive/gen_1_best_1"
    },
    {
      "id": "gen1_c4",
      "cycles": 58000,
      "parent": "gen0_c0",
      "description": "Pre-loaded all hash constants in init phase",
      "path": "archive/gen_1_best_2"
    }
  ],
  "lineage": {
    "gen0_baseline": [],
    "gen0_c2": ["VLIW hash packing"],
    "gen1_c0": ["VLIW hash packing", "vectorized batch"],
    "gen1_c3": ["const preload"]
  }
}
```

### Notes

* `description`: free-text explanation from agent
* `lineage`: ancestor chain for **ancestor-aware prompting**

---

## Agent Strategy: Fully Autonomous

Agents are **not given a predefined optimization catalog**.

Each agent:

* Receives only the **parent code**
* Knows the **machine architecture**
* Applies **exactly ONE optimization**
* Documents its change briefly

### Diversity via Stochasticity

* Identical prompts → natural variation
* Convergence is allowed and expected
* Beam pruning selects the strongest ideas

---

## Pipeline Execution Flow

### Phase 1: Initialization

1. Create directory structure
2. Copy baseline `perf_takehome.py` to 5 slots
3. Symlink `problem.py` and `tests/` (read-only)
4. Initialize `state.json` (`generation = 0`)
5. Measure baseline cycles (~147,734)

---

### Phase 2: Generation Loop

#### STEP A: Select Parents

* Generation 0: expand baseline (5 attempts)
* Later: expand all 3 beam members (15 attempts)

---

#### STEP B: Prepare Candidates (15 parallel)

For each parent `p ∈ {0,1,2}`, slot `i ∈ {0..4}`:

1. Copy parent `perf_takehome.py` → `workspace/p{p}_i{i}/`
2. Spawn Task agent with **ancestor-only context**
3. Agent applies **ONE optimization**
4. Record:

   ```
   slot → (parent_id, agent_description)
   ```

---

#### STEP C: Measure (Parallel)

For each slot:

```bash
cd beam_search/workspace/pX_iY
python tests/submission_tests.py 2>&1
```

* Parse `CYCLES: NNNN`
* Errors → mark as `FAILED`

---

#### STEP D: Update Beam

1. Combine:

   * Existing beam (3)
   * New candidates (≤15)
2. Sort by cycles (ascending)
3. Keep top 3
4. Archive survivors:

   ```
   archive/gen_N_best_M/
   ```
5. Update `state.json`
6. Append to `log.txt`

---

#### STEP E: Termination Conditions

Stop if:

* No improvement in last `N` generations
* Target cycles achieved (optional, e.g. <1500)
* All improvements exhausted

Else:

```
generation++
repeat
```

---

## Full Parallel Expansion (15 Slots)

1. Copy 3 parent codes → 15 slots
2. Spawn **15 Task agents in ONE message**
3. Wait for completion
4. Measure all 15 (parallel)
5. Combine: `15 new + 3 existing`
6. Keep top 3

---

## Safety & Correctness Guarantees

### 1. Test Protection

```bash
git diff origin/main tests/
# Must be empty
```

* `tests/` is symlinked read-only

---

### 2. Parallel State Safety

```python
import fcntl

with open("state.json", "r+") as f:
    fcntl.flock(f.fileno(), fcntl.LOCK_EX)
    # read → modify → write
    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
```

---

### 3. Measurement Isolation

* Each run in its own subprocess
* Timeout: 5 minutes
* Capture stdout + stderr
* Parse:

  ```
  CYCLES: NNNN
  ```

---

## Implementation Options

### Option A: Script-Based (Recommended)

* `beam_search.py` orchestrates everything
* Uses `subprocess` for parallelism
* Agents modify code via AST or text edits

### Option B: Claude Code Agents

* Task agents perform edits
* Coordinator handles state
* More flexible, harder to parallelize safely

---

## Verification Checklist (Per Generation)

```bash
# Tests unchanged
git diff origin/main ../../tests/

# Correctness
python tests/submission_tests.py
```

---

## Expected Performance Trajectory

| Generation | Expected Cycles |
| ---------- | --------------- |
| 0          | 50k–100k        |
| 1–3        | 10k–30k         |
| 4–6        | 2k–5k           |
| 7+         | → 1500          |

---

## Files to Create

1. `beam_search/`
2. `beam_search.py` – orchestrator
3. `measure.py` – cycle parsing utility

---

## Design Decisions (Confirmed)

* Agents apply improvements (not scripted rules)
* Failures marked as `FAILED`, skipped
* Terminate on convergence, not fixed target

---

## Agent Isolation: Ancestor-Only Knowledge

### Agents Receive:

* Parent code
* Ancestor improvement list
* Architecture description
* Instruction: **make ONE improvement**

### Agents Do NOT Receive:

* Beam state
* Sibling info
* Cycle counts
* Archive access
* Other conversations

This ensures **true beam search**, not cross-branch leakage.

---

## Example Agent Prompt

```
Optimize a VLIW SIMD kernel. Goal: minimize cycles.

Machine:
- 12 ALU, 6 VALU, 2 loads, 2 stores, 1 flow
- SIMD width = 8

Prior optimizations:
- VLIW hash packing
- vectorized batch

File:
beam_search/workspace/p0_i3/perf_takehome.py

Make ONE improvement.
Do NOT modify tests/.
Briefly document what you changed.
```

---

## Execution State Machine

```
INIT
 └─ Measure baseline
 └─ generation = 0, beam = [baseline]

EXPAND
 └─ 5× improvements per beam member

MEASURE
 └─ Run all candidates in parallel

PRUNE
 └─ Keep top 3

CHECK
 ├─ No improvement? → convergence++
 ├─ convergence ≥ 3 → DONE
 └─ else → generation++ → EXPAND
```

---

If you want, I can:

* Turn this into a **README.md**
* Generate **beam_search.py skeleton**
* Formalize this as a **research-method section**
* Or compress it into an **execution checklist**

Just say the word.
