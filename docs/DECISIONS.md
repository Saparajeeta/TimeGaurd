# Architecture & Engineering Decisions (`DECISIONS.md`)

## ADR-01: Governed Propose-Verify-Approve Separation
- **Context:** Timecard edits directly affect gross wages, overtime compliance, and statutory meal/rest obligations. Allowing an LLM tool-calling loop to mutate SQLite or compute pay creates unacceptable hallucination and prompt-injection risk.
- **Decision:** Enforce a strict capability boundary:
  1. `Rules Engine` (`backend/app/rules/engine.py`) is pure deterministic Python.
  2. `LLMClient` (`OllamaClient` / `MockLLMClient`) receives read-only minimal JSON context and returns a raw string that must parse into `Proposal`. It holds no database handle, no pay rates, and no write tools.
  3. `Validator Harness` (`V1–V8`) deterministically verifies schema, rule allowlists, rule/punch grounding, schedule window bounds, and full timecard simulation before any proposal reaches the UI.
  4. `Approval Gate` (`POST /exceptions/{id}/decision`) is the **only** code path capable of mutating `punches` in SQLite, gated by human role checks.

## ADR-02: Simulate-Then-Verify (`V6`) for Zero Escaped Violations
- **Context:** A syntactically valid fix for one exception can silently create another policy breach (for example, adding a missing `17:00 OUT` punch on an `09:00–17:00` shift where no meal break was recorded resolves `R-MISSED-OUT` but creates `R-BREAK-MISSING`, or pushes daily net hours over `max_daily_hours` into `R-OT-DAILY`).
- **Decision:** `check_v6_simulate_then_verify` clones the day's punches in memory (`apply_proposal_to_punches`), reruns all 9 rules across the day, adjacent shifts, and ISO payroll week, and rejects any proposal where `(after_rules - before_rules)` is non-empty or where a mutating action leaves `target_rule_id` active. Even the deterministic `Fallback` runs through `V1–V8` before falling back to `FLAG_FOR_MANAGER`.

## ADR-03: Logical `work_date` Anchor for Overnight Shifts & `V4` Ownership
- **Context:** Retail logistics and healthcare schedules frequently span midnight (`22:00 Tue -> 06:00 Wed`) or have clock-ins a few minutes before midnight (`23:55 Sun` for a `00:00 Mon` shift). Naive calendar-date grouping splits an overnight shift into a false `R-MISSED-OUT` on Tuesday and a false `R-MISSED-IN` on Wednesday.
- **Decision:** Bind each punch to a logical shift anchor `work_date` via `resolve_work_date_for_punch` (`rules/time_utils.py`) using open `IN` sessions (up to 18h) and `[scheduled_start - 3h, scheduled_end + 4h]` shift windows. Additionally, for `R-REST-GAP` (clopening across consecutive days), `evidence_punch_ids` references today's offending `IN` punch (preserving `V4` same-day ownership) while recording `previous_out_punch_id` and `rest_gap_hours` in structured `details`.

## ADR-04: Non-Destructive `ADJUST_PUNCH` (`is_superseded`) over Hard Deletes
- **Context:** Enterprise HCM platforms never hard-delete raw badge terminal punches because payroll auditors must see original clock events.
- **Decision:** Keep the `ActionType` enum free of `DELETE_PUNCH`. Duplicate badge taps (`R-DUP-PUNCH`) are resolved via `ADJUST_PUNCH` with `mark_duplicate_superseded=true`, which sets `is_superseded=1` on the duplicate record while keeping the original terminal row intact in SQLite.

## ADR-05: Two-Person Integrity on High Pay Impact (`V7`)
- **Context:** Large hour adjustments or overtime approvals near payroll cutoff carry heightened financial and compliance risk.
- **Decision:** `compute_pay_impact` calculates non-pyramiding daily + weekly regular and overtime deltas. When `|total_hours_delta| > high_impact_threshold_hours` or overtime exposure meets `high_impact_ot_hours`, `requires_second_approver` is set. Step 1 transitions the exception to `PENDING_SECOND_APPROVAL` without modifying the timecard, and Step 2 enforces `actor_id != first_approved_by` (`HTTP 409` if the same manager tries to approve twice).

## ADR-06: Tamper-Evident Canonical SHA-256 Audit Chain
- **Context:** Standard database tables can be silently altered by anyone with file/DBA access to SQLite.
- **Decision:** Store canonical sorted JSON payloads (with raw employee notes replaced by SHA-256 hashes) in `audit_ledger`, chaining each row via `sha256(prev_hash | ts | trace_id | actor | event_type | canonical_payload)`. `GET /audit/verify` recomputes the entire chain from `GENESIS_HASH` (`"0" * 64`) and pinpoints the exact `broken_at_id` if tampered.
