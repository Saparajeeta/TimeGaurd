# AI Coding Tool Usage & Defect Catch Log (`AI_USAGE.md`)

## 1. Where AI Pair-Programming Was Used
- **Phase 0 Contract & Schema Scaffolding:** Generating boilerplate Pydantic v2 models, exported JSON Schemas (`proposal.schema.json`), OpenAPI drift check scripts, and TypeScript interfaces matching `openapi.json`.
- **Synthetic Benchmark & Seed Scenarios:** Drafting initial shift/punch fixture templates across the 9 policy rules for `seed.py` and `scripts/generate_eval_data.py`.
- **Frontend UI Components:** Structuring the minimal React + TypeScript Inbox, Timeline bar, V1–V8 checklist cards, and Audit verification table.

---

## 2. Specific Places Initial AI Output / Assumptions Were Wrong — and How We Caught Them

### Catch #1: Naive Missed Punch-Out Proposal Silently Created `R-BREAK-MISSING`
- **What went wrong:** For `R-MISSED-OUT` on a standard `09:00–17:00` (8-hour) shift where an employee clocked `IN` at `09:00` and recorded **zero** meal-break punches, an initial rule-of-thumb heuristic proposed `ADD_MISSING_PUNCH(OUT, 17:00)`. Closing the shift at `17:00` produced `8.0` continuous worked hours (`> break_after_hours = 6.0`) with `0` break minutes, introducing a brand-new `R-BREAK-MISSING` violation!
- **How we caught it:** Validator check `V6` (`check_v6_simulate_then_verify`) simulated the timecard copy, reran `evaluate_timecard_rules`, saw `after_rules - before_rules == {"R-BREAK-MISSING"}`, and rejected the proposal with `V6_SIMULATION_FAILED` (codified in `test_v6_simulate_then_verify_rejects_new_exception_introduction`).
- **How we fixed it:** Updated the proposer logic so that when closing an unclosed shift at `scheduled_end` would exceed `break_after_hours` without recorded break punches, it proposes `REQUEST_EMPLOYEE_CLARIFICATION` (`needs_human=true`) instead of guessing whether the employee took an unpaid meal break.

### Catch #2: Contradictory Reversed Punches Fooled Single-Rule `R-MISSED-IN` Branch (`EVAL-ADV-05`)
- **What went wrong:** In adversarial case `EVAL-ADV-05`, an employee had an orphan morning `OUT` at `09:02` followed by an unclosed evening `IN` at `17:01` on a `09:00–17:00` shift (triggering `R-MISSED-IN`, `R-MISSED-OUT`, and `R-UNAUTH-EARLY-LATE` simultaneously). The initial `MockLLMClient` `R-MISSED-IN` handler inspected only `out_punches[0] - scheduled_start` (`09:02 - 09:00 = 2 minutes <= 6.0h`) and proposed `ADD_MISSING_PUNCH(IN, 09:00)` with `needs_human=false` instead of escalating a clearly contradictory punch sequence!
- **How we caught it:** Running `python scripts/eval.py` against `data/eval_cases.jsonl` flagged `ACTION DIFF: EVAL-ADV-05 ADD_MISSING_PUNCH vs ['REQUEST_EMPLOYEE_CLARIFICATION', 'FLAG_FOR_MANAGER']`.
- **How we fixed it:** Checked `co_triggered_rules` for co-occurring `R-MISSED-OUT` inside `R-MISSED-IN` handling so reversed/contradictory punch pairs always escalate via `REQUEST_EMPLOYEE_CLARIFICATION` (`needs_human=true`).

### Catch #3: Random Minute Jitter Broke the Exact `6.00h` Meal-Break Boundary Case (`EVAL-NORM-11`)
- **What went wrong:** In `scripts/generate_eval_data.py`, variant 5 of `R-MISSED-IN` was designed to test the exact `6.0h` `break_after_hours` boundary (`11:00–17:00` shift with `0` break). However, applying random clock-out jitter (`17:03:00`) made net worked hours `6.05h > 6.00h` once `11:00 IN` was added, which legitimately triggered `R-BREAK-MISSING` in `V6`!
- **How we caught it:** `scripts/eval.py` reported `EVAL-NORM-11` escalating instead of resolving via `ADD_MISSING_PUNCH`.
- **How we fixed it:** Pinned the exact-boundary test case (`i == 4`) to `17:00:00` (`6.00h` exact) and added dedicated unit tests in `test_rules.py` verifying `6.00h` passes while `> 6.00h` triggers `R-BREAK-MISSING`.

### Catch #4: Cross-Day `R-REST-GAP` Evidence IDs vs. `V4` Same-Day Ownership Invariant
- **What went wrong:** Initially, `R-REST-GAP` (clopening rest shortfall between yesterday's `OUT` and today's `IN`) considered placing both `[yesterday_out_id, today_in_id]` into `evidence_punch_ids`. However, validator invariant `V4` strictly enforces that every `punch_id` in `evidence_punch_ids` belongs to `(exception.employee_id, exception.work_date)`. Including yesterday's `punch_id` would cause valid `R-REST-GAP` proposals to fail `V4_INVALID_EVIDENCE_PUNCH`!
- **How we caught it:** Cross-checking `V4` contract requirements against overnight and rest-gap rules during Phase 0/1 design review.
- **How we fixed it:** Anchored `evidence_punch_ids` for `R-REST-GAP` to today's offending `IN` punch (`work_date == exception.work_date`) and placed `previous_out_punch_id` and `previous_out_timestamp` inside structured `details`.

### Catch #5: Assumed Uniform Licensing Across Qwen2.5 Parameter Sizes
- **What went wrong:** Assuming all Qwen2.5 models share the same licence is unsafe — `Qwen2.5-3B` and `Qwen2.5-72B` use custom Qwen licences, and Meta's `Llama-3.1-8B` carries employment-specific Acceptable Use clauses.
- **How we caught it:** Fetching the primary Hugging Face `README.md` / `LICENSE` and Meta `USE_POLICY.md` files directly during `docs/MODEL_LICENCE.md` verification.
- **How we fixed it:** Verified `Qwen/Qwen2.5-7B-Instruct` is explicitly `Apache-2.0`, documented the size caveat, and mapped every employment/privacy clause of Meta's Llama 3.1 AUP to concrete code controls.
