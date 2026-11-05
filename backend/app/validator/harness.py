"""End-to-end Proposer + Validator Harness with up to 2 retries and deterministic fallback."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.llm.client import LLMClient
from app.llm.context_builder import SYSTEM_PROMPT, build_llm_context, build_user_prompt
from app.rules.engine import TimecardEvaluationInput
from app.schemas.domain import ProposalSource, PunchRecord
from app.schemas.proposal import Proposal

from .checks import ValidationBundle, validate_proposal_full
from .fallback import build_deterministic_fallback

MAX_RETRIES = 2  # Initial attempt + up to 2 retries = max 3 LLM attempts


@dataclass(frozen=True)
class AttemptFailureRecord:
    attempt_number: int
    failure_codes: list[str]
    details: str


@dataclass(frozen=True)
class ProposalRunOutcome:
    bundle: ValidationBundle
    source: ProposalSource
    model_name: str
    attempts: int
    retry_errors: list[str]
    attempt_failures: list[AttemptFailureRecord]
    total_latency_ms: float
    prompt_tokens: Optional[int]
    completion_tokens: Optional[int]
    used_first_try_valid_schema: bool


def run_governed_proposer(
    *,
    llm_client: LLMClient,
    exception_id: str,
    target_rule_id: str,
    triggered_rule_ids: list[str],
    evidence_summary: str,
    eval_input: TimecardEvaluationInput,
    all_known_punches: list[PunchRecord],
    hourly_rate: float,
    forbidden_names: list[str] | None = None,
) -> ProposalRunOutcome:
    """Execute Context Builder -> LLM Proposer -> V1-V8 -> up to 2 retries -> Deterministic Fallback."""
    context = build_llm_context(
        exception_id=exception_id,
        employee_id=eval_input.employee_id,
        work_date=eval_input.work_date,
        target_rule_id=target_rule_id,
        triggered_rule_ids=triggered_rule_ids,
        evidence_summary=evidence_summary,
        day_shifts=eval_input.day_shifts,
        day_punches=eval_input.day_punches,
        policy=eval_input.policy,
        forbidden_names=forbidden_names,
    )
    json_schema = Proposal.model_json_schema()

    retry_feedback: list[str] = []
    attempt_failures: list[AttemptFailureRecord] = []
    total_latency_ms = 0.0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    has_token_counts = False
    first_try_schema_valid = False
    last_model_name = llm_client.model_name

    for attempt_num in range(1, MAX_RETRIES + 2):
        user_prompt = build_user_prompt(
            context, retry_feedback=retry_feedback if retry_feedback else None
        )
        try:
            gen = llm_client.propose(
                context=context,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
                json_schema=json_schema,
                retry_feedback=retry_feedback if retry_feedback else None,
            )
            total_latency_ms += gen.latency_ms
            last_model_name = gen.model_name
            if gen.prompt_tokens is not None:
                total_prompt_tokens += gen.prompt_tokens
                has_token_counts = True
            if gen.completion_tokens is not None:
                total_completion_tokens += gen.completion_tokens
                has_token_counts = True
            raw_text = gen.raw_text
        except Exception as exc:
            err_msg = f"LLM_TRANSPORT_ERROR: {exc}"
            retry_feedback.append(err_msg)
            attempt_failures.append(
                AttemptFailureRecord(
                    attempt_number=attempt_num,
                    failure_codes=["LLM_TRANSPORT_ERROR"],
                    details=str(exc),
                )
            )
            continue

        bundle = validate_proposal_full(
            raw_text,
            expected_exception_id=exception_id,
            target_rule_id=target_rule_id,
            triggered_rule_ids=triggered_rule_ids,
            eval_input=eval_input,
            all_known_punches=all_known_punches,
            hourly_rate=hourly_rate,
        )

        if attempt_num == 1 and bundle.checks and bundle.checks[0].passed:
            first_try_schema_valid = True

        if bundle.all_blocking_passed:
            return ProposalRunOutcome(
                bundle=bundle,
                source=ProposalSource.AI,
                model_name=last_model_name,
                attempts=attempt_num,
                retry_errors=retry_feedback,
                attempt_failures=attempt_failures,
                total_latency_ms=round(total_latency_ms, 2),
                prompt_tokens=total_prompt_tokens if has_token_counts else None,
                completion_tokens=total_completion_tokens if has_token_counts else None,
                used_first_try_valid_schema=first_try_schema_valid,
            )

        failed_codes = [
            c.failure_code for c in bundle.checks if c.blocking and not c.passed and c.failure_code
        ]
        combined_err = "; ".join(bundle.blocking_errors)
        retry_feedback.append(combined_err)
        attempt_failures.append(
            AttemptFailureRecord(
                attempt_number=attempt_num,
                failure_codes=failed_codes,
                details=combined_err,
            )
        )

    # Exhausted all attempts -> invoke deterministic fallback (source=FALLBACK)
    fallback_bundle = build_deterministic_fallback(
        exception_id=exception_id,
        target_rule_id=target_rule_id,
        triggered_rule_ids=triggered_rule_ids,
        eval_input=eval_input,
        all_known_punches=all_known_punches,
        hourly_rate=hourly_rate,
    )
    # Attach warning banner noting fallback activation if not already present
    banner = fallback_bundle.warning_banner or (
        "Deterministic fallback engaged after AI proposal failed validator invariants."
    )
    fallback_bundle = ValidationBundle(
        proposal=fallback_bundle.proposal,
        checks=fallback_bundle.checks,
        all_blocking_passed=fallback_bundle.all_blocking_passed,
        blocking_errors=fallback_bundle.blocking_errors,
        pay_impact=fallback_bundle.pay_impact,
        requires_second_approver=fallback_bundle.requires_second_approver,
        warning_banner=banner,
    )

    return ProposalRunOutcome(
        bundle=fallback_bundle,
        source=ProposalSource.FALLBACK,
        model_name=f"deterministic-fallback(after:{last_model_name})",
        attempts=MAX_RETRIES + 1,
        retry_errors=retry_feedback,
        attempt_failures=attempt_failures,
        total_latency_ms=round(total_latency_ms, 2),
        prompt_tokens=total_prompt_tokens if has_token_counts else None,
        completion_tokens=total_completion_tokens if has_token_counts else None,
        used_first_try_valid_schema=first_try_schema_valid,
    )
