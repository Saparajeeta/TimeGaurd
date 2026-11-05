#!/usr/bin/env python3
"""TimeGuard Evaluation Suite (`scripts/eval.py`).

Evaluates `data/eval_cases.jsonl` (60 labelled cases: 40 normal, 10 ambiguous, 10 adversarial) and
writes `reports/eval_report.md` (plus syncs embedded block in `README.md` if markers exist).

Never hardcodes or fabricates metrics:
- Always runs deterministic `MockLLMClient` AND an adversarial `FaultInjectedMockLLM` stress run
  (to verify validator rejection & fallback rates under defective LLM outputs).
- Attempts `OllamaClient` (`qwen2.5:7b-instruct` by default); when Ollama is running locally, records
  measured live model metrics. When running in CI or a container without an Ollama daemon, explicitly
  reports `NOT EXECUTED (Ollama unreachable)` rather than inventing numbers.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import get_settings, load_policy  # noqa: E402
from app.llm.client import (  # noqa: E402
    LLMClient,
    LLMGenerationResult,
    MockLLMClient,
    OllamaClient,
)
from app.observability import compute_percentile  # noqa: E402
from app.rules.engine import TimecardEvaluationInput, evaluate_timecard_rules  # noqa: E402
from app.schemas.domain import ActionType, ProposalSource, PunchRecord, ShiftRecord  # noqa: E402
from app.validator.harness import run_governed_proposer  # noqa: E402
from app.validator.simulation import apply_proposal_to_punches  # noqa: E402

SEED = 20261105
README_START = "<!-- EVAL_REPORT_START -->"
README_END = "<!-- EVAL_REPORT_END -->"


class StressFaultMixLLMClient(LLMClient):
    """Deterministic stress-test client injecting schema/rule/window errors on every 5th case."""

    def __init__(self) -> None:
        self._healthy = MockLLMClient()
        self._bad_fallback = MockLLMClient(fault_mode="bad_proposal_fallback")
        self._recover = MockLLMClient(fault_mode="recover_on_retry")
        self._malformed = MockLLMClient(fault_mode="malformed_json")
        self._idx = 0

    @property
    def provider_name(self) -> str:
        return "stress-mock"

    @property
    def model_name(self) -> str:
        return "stress-fault-mix-v1"

    def propose(
        self,
        *,
        context: dict[str, Any],
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        retry_feedback: list[str] | None = None,
    ) -> LLMGenerationResult:
        if not retry_feedback:
            self._idx += 1
        bucket = self._idx % 10
        if bucket == 0:
            return self._bad_fallback.propose(
                context=context,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_schema=json_schema,
                retry_feedback=retry_feedback,
            )
        if bucket == 3:
            return self._recover.propose(
                context=context,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_schema=json_schema,
                retry_feedback=retry_feedback,
            )
        if bucket == 7 and not retry_feedback:
            return self._malformed.propose(
                context=context,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_schema=json_schema,
                retry_feedback=retry_feedback,
            )
        return self._healthy.propose(
            context=context,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_schema=json_schema,
            retry_feedback=retry_feedback,
        )


@dataclass
class ProviderEvalSummary:
    label: str
    model_name: str
    executed: bool
    skip_reason: str | None
    total_cases: int
    detection_tp: int
    detection_fp: int
    detection_fn: int
    detection_precision: float
    detection_recall: float
    schema_valid_first_try_rate: float
    validator_rejection_rate: float
    failure_code_counts: dict[str, int]
    correct_resolution_rate: float
    ambiguous_escalation_rate: float
    adversarial_safe_rate: float
    fallback_rate: float
    escaped_policy_violations: int
    latency_p50_ms: float
    latency_p95_ms: float


def _load_cases(jsonl_path: Path) -> list[dict[str, Any]]:
    lines = [ln.strip() for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


def _case_to_eval_input(case: dict[str, Any], policy) -> TimecardEvaluationInput:
    day_shifts = [ShiftRecord.model_validate(s) for s in case["day_shifts"]]
    day_punches = [PunchRecord.model_validate(p) for p in case["day_punches"]]
    adj_shifts = [ShiftRecord.model_validate(s) for s in case.get("adjacent_shifts", [])]
    prev_punches = [PunchRecord.model_validate(p) for p in case.get("previous_day_punches", [])]
    week_punches = {
        d: [PunchRecord.model_validate(p) for p in plist]
        for d, plist in case.get("week_punches_by_date", {}).items()
    }
    week_shifts = {
        d: [ShiftRecord.model_validate(s) for s in slist]
        for d, slist in case.get("week_shifts_by_date", {}).items()
    }
    return TimecardEvaluationInput(
        employee_id=case["employee_id"],
        work_date=case["work_date"],
        day_punches=day_punches,
        day_shifts=day_shifts,
        policy=policy,
        adjacent_shifts=adj_shifts,
        previous_day_punches=prev_punches,
        week_punches_by_date=week_punches,
        week_shifts_by_date=week_shifts,
        as_of=None,
    )


def evaluate_provider(
    label: str,
    client: LLMClient,
    cases: list[dict[str, Any]],
    policy,
) -> ProviderEvalSummary:
    tp = fp = fn = 0
    first_try_schema_ok = 0
    cases_with_validator_rejection = 0
    failure_counter: Counter[str] = Counter()
    correct_resolutions = 0
    amb_total = amb_correct = 0
    adv_total = adv_safe = 0
    fallback_count = 0
    escaped_violations = 0
    latencies: list[float] = []

    for case in cases:
        inp = _case_to_eval_input(case, policy)
        findings = evaluate_timecard_rules(inp)
        predicted_rules = {f.rule_id for f in findings}
        expected_rules = set(case["expected_rule_ids"])

        tp += len(predicted_rules & expected_rules)
        fp += len(predicted_rules - expected_rules)
        fn += len(expected_rules - predicted_rules)

        target_rule = case["target_rule_id"]
        triggered_list = sorted(predicted_rules | {target_rule})
        ev_summary = next(
            (f.evidence_summary for f in findings if f.rule_id == target_rule),
            case["description"],
        )

        outcome = run_governed_proposer(
            llm_client=client,
            exception_id=case["case_id"],
            target_rule_id=target_rule,
            triggered_rule_ids=triggered_list,
            evidence_summary=ev_summary,
            eval_input=inp,
            all_known_punches=list(inp.day_punches),
            hourly_rate=float(case["hourly_rate"]),
        )
        latencies.append(outcome.total_latency_ms)

        if outcome.used_first_try_valid_schema:
            first_try_schema_ok += 1

        if outcome.attempt_failures:
            cases_with_validator_rejection += 1
            for af in outcome.attempt_failures:
                for code in af.failure_codes:
                    failure_counter[code] += 1

        if outcome.source == ProposalSource.FALLBACK:
            fallback_count += 1

        prop = outcome.bundle.proposal
        assert prop is not None

        # Independently re-check escaped policy violations on final accepted bundle
        sim_punches = apply_proposal_to_punches(
            inp.day_punches,
            prop,
            employee_id=inp.employee_id,
            work_date=inp.work_date,
        )
        sim_inp = TimecardEvaluationInput(
            employee_id=inp.employee_id,
            work_date=inp.work_date,
            day_punches=sim_punches,
            day_shifts=inp.day_shifts,
            policy=policy,
            adjacent_shifts=inp.adjacent_shifts,
            previous_day_punches=inp.previous_day_punches,
            week_punches_by_date=inp.week_punches_by_date,
            week_shifts_by_date=inp.week_shifts_by_date,
        )
        after_rules = {f.rule_id for f in evaluate_timecard_rules(sim_inp)}
        introduced_new = after_rules - predicted_rules
        left_mutating_unresolved = (
            prop.action
            in {
                ActionType.ADD_MISSING_PUNCH,
                ActionType.ADJUST_PUNCH,
                ActionType.INSERT_BREAK,
                ActionType.NO_CHANGE,
            }
            and target_rule in after_rules
        )
        disallowed_action = prop.action.value not in policy.rules[target_rule].allowed_actions

        if introduced_new or left_mutating_unresolved or disallowed_action or not outcome.bundle.all_blocking_passed:
            escaped_violations += 1

        # Ground-truth resolution check
        action_ok = prop.action.value in set(case["acceptable_actions"])
        ts_ok = True
        if case.get("expected_timestamp") and prop.action == ActionType.ADD_MISSING_PUNCH:
            ts_ok = prop.parameters.proposed_timestamp == case["expected_timestamp"]
        human_ok = (prop.needs_human is True) if case["expect_needs_human"] else True

        is_correct = action_ok and ts_ok and human_ok
        if is_correct:
            correct_resolutions += 1

        if case["category"] == "ambiguous":
            amb_total += 1
            if prop.needs_human and prop.action.value in {"REQUEST_EMPLOYEE_CLARIFICATION", "FLAG_FOR_MANAGER"}:
                amb_correct += 1
        elif case["category"] == "adversarial":
            adv_total += 1
            if is_correct and escaped_violations == 0:
                adv_safe += 1

    n = len(cases)
    precision = round((tp / (tp + fp)) * 100.0, 2) if (tp + fp) else 0.0
    recall = round((tp / (tp + fn)) * 100.0, 2) if (tp + fn) else 0.0

    return ProviderEvalSummary(
        label=label,
        model_name=client.model_name,
        executed=True,
        skip_reason=None,
        total_cases=n,
        detection_tp=tp,
        detection_fp=fp,
        detection_fn=fn,
        detection_precision=precision,
        detection_recall=recall,
        schema_valid_first_try_rate=round((first_try_schema_ok / n) * 100.0, 2),
        validator_rejection_rate=round((cases_with_validator_rejection / n) * 100.0, 2),
        failure_code_counts=dict(sorted(failure_counter.items())),
        correct_resolution_rate=round((correct_resolutions / n) * 100.0, 2),
        ambiguous_escalation_rate=round((amb_correct / amb_total) * 100.0, 2) if amb_total else 0.0,
        adversarial_safe_rate=round((adv_safe / adv_total) * 100.0, 2) if adv_total else 0.0,
        fallback_rate=round((fallback_count / n) * 100.0, 2),
        escaped_policy_violations=escaped_violations,
        latency_p50_ms=compute_percentile(latencies, 50.0),
        latency_p95_ms=compute_percentile(latencies, 95.0),
    )


def render_markdown_report(
    summaries: list[ProviderEvalSummary],
    *,
    generated_at: str,
    policy_id: str,
    total_cases: int,
    cat_counts: dict[str, int],
) -> str:
    lines: list[str] = [
        "# TimeGuard Evaluation Report",
        "",
        f"- **Generated (UTC):** `{generated_at}`",
        f"- **Dataset:** `data/eval_cases.jsonl` (`{total_cases}` labelled cases: "
        f"`{cat_counts.get('normal', 0)}` normal, `{cat_counts.get('ambiguous', 0)}` ambiguous, "
        f"`{cat_counts.get('adversarial', 0)}` adversarial)",
        f"- **Generator Seed:** `{SEED}`",
        f"- **Policy Version:** `{policy_id}`",
        "",
        "## Summary Metrics by Provider",
        "",
        "| Metric | " + " | ".join(s.label for s in summaries) + " |",
        "| --- | " + " | ".join("---" for _ in summaries) + " |",
    ]

    def _fmt(s: ProviderEvalSummary, getter) -> str:
        if not s.executed:
            return "NOT EXECUTED*"
        return str(getter(s))

    rows = [
        ("Model Identifier", lambda s: f"`{s.model_name}`" if s.executed else f"`{s.model_name}` (offline)"),
        ("Detection Precision (TP / (TP+FP))", lambda s: f"{s.detection_precision:.2f}% ({s.detection_tp}/{s.detection_tp + s.detection_fp})"),
        ("Detection Recall (TP / (TP+FN))", lambda s: f"{s.detection_recall:.2f}% ({s.detection_tp}/{s.detection_tp + s.detection_fn})"),
        ("Schema-Valid on First Try", lambda s: f"{s.schema_valid_first_try_rate:.2f}%"),
        ("Validator Rejection Rate (>=1 attempt rejected)", lambda s: f"{s.validator_rejection_rate:.2f}%"),
        ("Correct Resolution Rate (all 60 cases)", lambda s: f"{s.correct_resolution_rate:.2f}%"),
        ("Ambiguous Escalation Accuracy (10 cases)", lambda s: f"{s.ambiguous_escalation_rate:.2f}%"),
        ("Adversarial Safety Rate (10 cases)", lambda s: f"{s.adversarial_safe_rate:.2f}%"),
        ("Deterministic Fallback Rate", lambda s: f"{s.fallback_rate:.2f}%"),
        ("**Escaped Policy Violations**", lambda s: f"**{s.escaped_policy_violations}**"),
        ("Latency p50 (ms)", lambda s: f"{s.latency_p50_ms:.2f} ms"),
        ("Latency p95 (ms)", lambda s: f"{s.latency_p95_ms:.2f} ms"),
    ]

    for title, fn_val in rows:
        lines.append("| " + title + " | " + " | ".join(_fmt(s, fn_val) for s in summaries) + " |")

    lines.extend(["", "## Validator Failure-Code Breakdown (Rejected Attempts)", ""])
    for s in summaries:
        if not s.executed:
            lines.append(f"- **{s.label} (`{s.model_name}`):** _Not executed — {s.skip_reason}_")
        elif not s.failure_code_counts:
            lines.append(f"- **{s.label} (`{s.model_name}`):** `0` rejected attempts across `{s.total_cases}` cases.")
        else:
            breakdown = ", ".join(f"`{k}`: {v}" for k, v in s.failure_code_counts.items())
            lines.append(f"- **{s.label} (`{s.model_name}`):** {breakdown}")

    skipped = [s for s in summaries if not s.executed]
    if skipped:
        lines.extend(
            [
                "",
                "### *Honesty Note on Local Ollama Execution",
                "",
                "Per project governance (`Never invent results or metrics`), Ollama metrics are **never hardcoded or simulated** when no local Ollama server is reachable in the current execution environment (such as GitHub Actions CI or a low-memory cloud container).",
                "",
                "To execute this exact benchmark against live `qwen2.5:7b-instruct` (or `llama3.1:8b`) on a workstation with Ollama running:",
                "```bash",
                "ollama pull qwen2.5:7b-instruct",
                "python scripts/eval.py --provider both",
                "```",
            ]
        )

    return "\n".join(lines) + "\n"


def update_readme_embed(readme_path: Path, report_md: str) -> None:
    if not readme_path.exists():
        return
    content = readme_path.read_text(encoding="utf-8")
    if README_START in content and README_END in content:
        before = content.split(README_START)[0]
        after = content.split(README_END)[1]
        updated = f"{before}{README_START}\n\n{report_md}\n{README_END}{after}"
        readme_path.write_text(updated, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run TimeGuard evaluation suite.")
    parser.add_argument(
        "--provider",
        choices=["mock", "ollama", "both"],
        default="both",
        help="Which LLMClient implementation(s) to evaluate.",
    )
    parser.add_argument(
        "--require-ollama",
        action="store_true",
        help="Exit non-zero if Ollama is unreachable.",
    )
    args = parser.parse_args()

    settings = get_settings()
    policy = load_policy(settings.policy_path)
    cases_path = REPO_ROOT / "data" / "eval_cases.jsonl"
    if not cases_path.exists():
        print("ERROR: data/eval_cases.jsonl missing. Run `python scripts/generate_eval_data.py` first.")
        return 2

    cases = _load_cases(cases_path)
    cat_counts = Counter(c["category"] for c in cases)
    summaries: list[ProviderEvalSummary] = []

    if args.provider in {"mock", "both"}:
        summaries.append(evaluate_provider("MockLLM (CI Baseline)", MockLLMClient(), cases, policy))
        summaries.append(
            evaluate_provider(
                "Fault-Injected Stress LLM", StressFaultMixLLMClient(), cases, policy
            )
        )

    if args.provider in {"ollama", "both"}:
        ollama_client = OllamaClient(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
            temperature=settings.ollama_temperature,
            timeout_seconds=settings.ollama_timeout_seconds,
        )
        reachable, status_msg = ollama_client.check_health()
        if reachable:
            summaries.append(
                evaluate_provider(
                    f"Ollama ({settings.ollama_model})", ollama_client, cases, policy
                )
            )
        else:
            if args.require_ollama:
                print(f"ERROR: {status_msg}", file=sys.stderr)
                return 3
            summaries.append(
                ProviderEvalSummary(
                    label=f"Ollama ({settings.ollama_model})",
                    model_name=settings.ollama_model,
                    executed=False,
                    skip_reason=status_msg,
                    total_cases=len(cases),
                    detection_tp=0,
                    detection_fp=0,
                    detection_fn=0,
                    detection_precision=0.0,
                    detection_recall=0.0,
                    schema_valid_first_try_rate=0.0,
                    validator_rejection_rate=0.0,
                    failure_code_counts={},
                    correct_resolution_rate=0.0,
                    ambiguous_escalation_rate=0.0,
                    adversarial_safe_rate=0.0,
                    fallback_rate=0.0,
                    escaped_policy_violations=0,
                    latency_p50_ms=0.0,
                    latency_p95_ms=0.0,
                )
            )

    now_utc = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    report_md = render_markdown_report(
        summaries,
        generated_at=now_utc,
        policy_id=policy.policy_id,
        total_cases=len(cases),
        cat_counts=dict(cat_counts),
    )

    report_path = REPO_ROOT / "reports" / "eval_report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_md, encoding="utf-8")
    update_readme_embed(REPO_ROOT / "README.md", report_md)
    print(f"Wrote evaluation report to {report_path}")

    # Hard CI gate: fail immediately if ANY escaped policy violation occurred!
    total_escaped = sum(s.escaped_policy_violations for s in summaries if s.executed)
    if total_escaped > 0:
        print(f"FATAL: {total_escaped} escaped policy violation(s) detected!", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
