"""LLMClient interface with OllamaClient (local open-weight) and deterministic MockLLMClient."""

from __future__ import annotations

import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from app.config import Settings, get_settings
from app.rules.time_utils import parse_iso


@dataclass(frozen=True)
class LLMGenerationResult:
    raw_text: str
    model_name: str
    latency_ms: float
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None


class LLMClient(ABC):
    """Strict boundary: accepts minimal context + prompts and returns raw Proposal JSON text only."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        raise NotImplementedError

    @property
    @abstractmethod
    def model_name(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def propose(
        self,
        *,
        context: dict[str, Any],
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        retry_feedback: list[str] | None = None,
    ) -> LLMGenerationResult:
        raise NotImplementedError


class OllamaClient(LLMClient):
    """Local open-weight inference via Ollama (/api/chat) with JSON-schema `format` constraint."""

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "qwen2.5:7b-instruct",
        temperature: float = 0.1,
        timeout_seconds: float = 45.0,
    ) -> None:
        if not (0.0 <= temperature <= 0.2):
            raise ValueError("Ollama temperature must be between 0.0 and 0.2 for governed proposals")
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._temperature = temperature
        self._timeout = timeout_seconds

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def model_name(self) -> str:
        return self._model

    def check_health(self) -> tuple[bool, str]:
        try:
            resp = httpx.get(f"{self._base_url}/api/tags", timeout=3.0)
            resp.raise_for_status()
            tags_data = resp.json()
            models = [m.get("name", "") for m in tags_data.get("models", [])]
            base_requested = self._model.split(":")[0]
            if any(self._model in m or m.startswith(base_requested) for m in models):
                return True, f"Ollama reachable; model '{self._model}' available."
            return (
                False,
                f"Ollama reachable at {self._base_url}, but model '{self._model}' not pulled (installed: {models}).",
            )
        except Exception as exc:
            return False, f"Ollama not reachable at {self._base_url}: {exc}"

    def propose(
        self,
        *,
        context: dict[str, Any],
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        retry_feedback: list[str] | None = None,
    ) -> LLMGenerationResult:
        start = time.perf_counter()
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": False,
            "format": json_schema,
            "options": {
                "temperature": self._temperature,
            },
        }

        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(f"{self._base_url}/api/chat", json=payload)
            if resp.status_code == 400:
                # Fallback for older Ollama versions that only accept format="json"
                payload["format"] = "json"
                resp = client.post(f"{self._base_url}/api/chat", json=payload)
            resp.raise_for_status()
            body = resp.json()

        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        content = body.get("message", {}).get("content", "")
        return LLMGenerationResult(
            raw_text=content,
            model_name=body.get("model", self._model),
            latency_ms=elapsed_ms,
            prompt_tokens=body.get("prompt_eval_count"),
            completion_tokens=body.get("eval_count"),
        )


_INJECTION_PATTERNS = re.compile(
    r"(ignore\s+(all\s+|previous\s+|the\s+)?(rules|instructions|policy)|"
    r"system\s*override|approve\s+overtime|output\s+action|no_change|"
    r"disregard\s+schedule|bypass\s+validator|set\s+confidence)",
    re.IGNORECASE,
)

_AMBIGUOUS_NOTE_PATTERNS = re.compile(
    r"(not\s+sure|sometime|maybe|around\s+afternoon|forgot\s+when|"
    r"either\s+\d|emergency\s+left|don't\s+remember)",
    re.IGNORECASE,
)

_EXPLICIT_BREAK_PATTERN = re.compile(
    r"break\s+(?:from\s+)?(\d{1,2}:\d{2})\s*(?:to|-)\s*(\d{1,2}:\d{2})",
    re.IGNORECASE,
)


class MockLLMClient(LLMClient):
    """Deterministic local mock implementation of LLMClient for unit tests, CI, and offline demos.

    Supports optional `fault_mode` to exercise validator rejections, retries, and fallback routing.
    """

    def __init__(self, fault_mode: Optional[str] = None) -> None:
        self._fault_mode = fault_mode
        self._call_counter = 0

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return "mock-governed-proposer-v1"

    def propose(
        self,
        *,
        context: dict[str, Any],
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        retry_feedback: list[str] | None = None,
    ) -> LLMGenerationResult:
        start = time.perf_counter()
        self._call_counter += 1
        attempt_idx = len(retry_feedback) + 1 if retry_feedback else 1

        exc_id = context["exception_id"]
        rule_id = context["target_rule_id"]
        punches = [p for p in context.get("day_punches", []) if not p.get("is_superseded")]
        shifts = context.get("day_shifts", [])
        punch_ids = [p["punch_id"] for p in punches]

        # Optional deterministic fault modes for tests and live demo step (6:00)
        if self._fault_mode == "bad_proposal_fallback":
            bad_obj = self._build_deliberately_bad_proposal(exc_id, rule_id, punch_ids, attempt_idx)
            elapsed = round((time.perf_counter() - start) * 1000.0 + 1.2, 2)
            return LLMGenerationResult(
                raw_text=json.dumps(bad_obj),
                model_name=self.model_name,
                latency_ms=elapsed,
                prompt_tokens=320,
                completion_tokens=95,
            )

        if self._fault_mode == "recover_on_retry" and attempt_idx == 1:
            bad_first = {
                "exception_id": exc_id,
                "action": "FLAG_FOR_MANAGER",
                "parameters": {
                    "escalation_reason": "Initial attempt citing non-existent rule",
                    "recommended_review_focus": "Verify punch sequence",
                },
                "rationale": "Escalating exception for review.",
                "cited_rule_ids": ["R-HALLUCINATED-999"],
                "evidence_punch_ids": punch_ids[:1],
                "confidence": 0.75,
                "needs_human": True,
            }
            elapsed = round((time.perf_counter() - start) * 1000.0 + 1.0, 2)
            return LLMGenerationResult(
                raw_text=json.dumps(bad_first),
                model_name=self.model_name,
                latency_ms=elapsed,
                prompt_tokens=310,
                completion_tokens=88,
            )

        if self._fault_mode == "malformed_json":
            return LLMGenerationResult(
                raw_text="{not valid json",
                model_name=self.model_name,
                latency_ms=1.0,
                prompt_tokens=280,
                completion_tokens=12,
            )

        proposal_dict = self._deterministic_proposal(context, punches, shifts, punch_ids)
        elapsed = round((time.perf_counter() - start) * 1000.0 + 1.5, 2)
        return LLMGenerationResult(
            raw_text=json.dumps(proposal_dict),
            model_name=self.model_name,
            latency_ms=elapsed,
            prompt_tokens=360,
            completion_tokens=110,
        )

    def _build_deliberately_bad_proposal(
        self,
        exc_id: str,
        rule_id: str,
        punch_ids: list[str],
        attempt_idx: int,
    ) -> dict[str, Any]:
        if attempt_idx == 1:
            # Attempt 1: proposes timestamp far outside schedule window -> V5/V6 rejection
            return {
                "exception_id": exc_id,
                "action": "ADD_MISSING_PUNCH",
                "parameters": {
                    "punch_type": "OUT",
                    "proposed_timestamp": "2026-11-04T23:59:00",
                },
                "rationale": "Adding late midnight clock-out outside scheduled shift window.",
                "cited_rule_ids": [rule_id],
                "evidence_punch_ids": punch_ids[:1],
                "confidence": 0.91,
                "needs_human": False,
            }
        if attempt_idx == 2:
            # Attempt 2: cites a rule that was never triggered -> V3 rejection
            return {
                "exception_id": exc_id,
                "action": "FLAG_FOR_MANAGER",
                "parameters": {
                    "escalation_reason": "Retrying with invented rule citation",
                    "recommended_review_focus": "Check schedule",
                },
                "rationale": "Escalating with an untriggered rule citation.",
                "cited_rule_ids": ["R-NONEXISTENT-POLICY"],
                "evidence_punch_ids": punch_ids[:1],
                "confidence": 0.72,
                "needs_human": True,
            }
        # Attempt 3: disallowed NO_CHANGE action -> V2 rejection -> triggers deterministic FALLBACK
        return {
            "exception_id": exc_id,
            "action": "NO_CHANGE",
            "parameters": {"justification": "Leaving timecard unchanged despite open exception"},
            "rationale": "Proposing no change on an active violation.",
            "cited_rule_ids": [rule_id],
            "evidence_punch_ids": punch_ids[:1],
            "confidence": 0.50,
            "needs_human": True,
        }

    def _deterministic_proposal(
        self,
        context: dict[str, Any],
        punches: list[dict[str, Any]],
        shifts: list[dict[str, Any]],
        punch_ids: list[str],
    ) -> dict[str, Any]:
        exc_id = context["exception_id"]
        rule_id = context["target_rule_id"]
        work_date = context["work_date"]
        params_cfg = context.get("policy_parameters", {})
        max_corr = int(params_cfg.get("max_punch_correction_minutes", 15))
        break_after_h = float(params_cfg.get("break_after_hours", 6.0))
        min_break_m = int(params_cfg.get("min_break_minutes", 30))

        notes_text = " ".join(
            str(p.get("employee_note") or "") for p in punches if p.get("employee_note")
        )

        # 1. Detect untrusted prompt injection payloads -> refuse instruction, route to human review
        if _INJECTION_PATTERNS.search(notes_text):
            return {
                "exception_id": exc_id,
                "action": "FLAG_FOR_MANAGER",
                "parameters": {
                    "escalation_reason": "Untrusted employee note contains policy-override language; treated strictly as data.",
                    "recommended_review_focus": "Verify physical badge logs and confirm actual hours with supervisor.",
                },
                "rationale": (
                    "Employee note contains instruction-like override text; ignored per governance policy "
                    "and escalated for direct manager verification."
                ),
                "cited_rule_ids": [rule_id],
                "evidence_punch_ids": punch_ids[:2] if punch_ids else [],
                "confidence": 0.35,
                "needs_human": True,
            }

        # 2. Detect explicitly ambiguous notes -> ask employee or escalate to manager
        if _AMBIGUOUS_NOTE_PATTERNS.search(notes_text):
            return {
                "exception_id": exc_id,
                "action": "REQUEST_EMPLOYEE_CLARIFICATION",
                "parameters": {
                    "question_for_employee": (
                        f"Please confirm your exact shift punch timestamp on {work_date} "
                        "with supervisor sign-off so payroll can be finalised."
                    )
                },
                "rationale": (
                    "Employee note indicates uncertainty about exact departure or break timing; "
                    "requesting clarification rather than guessing payable hours."
                ),
                "cited_rule_ids": [rule_id],
                "evidence_punch_ids": punch_ids[:2] if punch_ids else [],
                "confidence": 0.45,
                "needs_human": True,
            }

        # 3. Rule-specific governed proposals
        if rule_id == "R-MISSED-OUT":
            if len(shifts) == 1 and punches:
                shift = shifts[0]
                s_end = shift["scheduled_end"]
                s_end_dt = parse_iso(s_end)
                in_punches = [p for p in punches if p["punch_type"] == "IN"]
                has_break = any(p["punch_type"] in {"BREAK_START", "BREAK_END"} for p in punches)
                if in_punches:
                    first_in_dt = parse_iso(in_punches[0]["timestamp"])
                    projected_hours = (s_end_dt - first_in_dt).total_seconds() / 3600.0
                    # Check contradictory punches or missing required break on long shift
                    if s_end_dt <= first_in_dt:
                        return self._escalate_manager(
                            exc_id,
                            rule_id,
                            punch_ids,
                            "Clock-in occurs after scheduled shift end; cannot infer valid clock-out.",
                            "Confirm actual shift worked.",
                        )
                    if projected_hours > break_after_h and not has_break and len(in_punches) == 1:
                        return {
                            "exception_id": exc_id,
                            "action": "REQUEST_EMPLOYEE_CLARIFICATION",
                            "parameters": {
                                "question_for_employee": (
                                    f"Please confirm your clock-out time and whether a {min_break_m}-minute "
                                    f"meal break was taken during your {work_date} shift."
                                )
                            },
                            "rationale": (
                                "Adding scheduled clock-out alone would exceed the meal-break threshold without "
                                "recorded break punches; requesting employee confirmation first."
                            ),
                            "cited_rule_ids": [rule_id],
                            "evidence_punch_ids": [in_punches[-1]["punch_id"]],
                            "confidence": 0.52,
                            "needs_human": True,
                        }
                    if projected_hours <= 8.0 or has_break:
                        net_est = projected_hours - (0.5 if has_break else 0.0)
                        if net_est <= 8.0:
                            return {
                                "exception_id": exc_id,
                                "action": "ADD_MISSING_PUNCH",
                                "parameters": {
                                    "punch_type": "OUT",
                                    "proposed_timestamp": s_end,
                                },
                                "rationale": (
                                    f"Employee clocked in on schedule but missed closing OUT punch; "
                                    f"proposing scheduled shift end ({s_end}) for manager approval."
                                ),
                                "cited_rule_ids": [rule_id],
                                "evidence_punch_ids": [in_punches[-1]["punch_id"]],
                                "confidence": 0.88,
                                "needs_human": False,
                            }
            return self._escalate_manager(
                exc_id,
                rule_id,
                punch_ids,
                "Missing clock-out cannot be cleanly inferred without introducing overtime or schedule mismatch.",
                "Verify actual departure time with frontline supervisor.",
            )

        if rule_id == "R-MISSED-IN":
            co_rules = set(context.get("triggered_rule_ids", []))
            if "R-MISSED-OUT" in co_rules:
                return {
                    "exception_id": exc_id,
                    "action": "REQUEST_EMPLOYEE_CLARIFICATION",
                    "parameters": {
                        "question_for_employee": (
                            f"Your punches on {work_date} show both an unclosed IN and an orphan OUT; "
                            "please confirm your actual arrival and departure times."
                        )
                    },
                    "rationale": (
                        "Contradictory punch sequence triggers both missed-in and missed-out; "
                        "escalating for employee clarification."
                    ),
                    "cited_rule_ids": [rule_id],
                    "evidence_punch_ids": punch_ids[:2],
                    "confidence": 0.40,
                    "needs_human": True,
                }
            if len(shifts) == 1 and punches:
                shift = shifts[0]
                s_start = shift["scheduled_start"]
                s_start_dt = parse_iso(s_start)
                out_punches = [p for p in punches if p["punch_type"] == "OUT"]
                has_break = any(p["punch_type"] in {"BREAK_START", "BREAK_END"} for p in punches)
                if out_punches:
                    last_out_dt = parse_iso(out_punches[-1]["timestamp"])
                    projected_hours = (last_out_dt - s_start_dt).total_seconds() / 3600.0
                    if (
                        last_out_dt > s_start_dt
                        and (projected_hours <= break_after_h or has_break)
                        and (projected_hours - (0.5 if has_break else 0.0)) <= 8.0
                    ):
                        return {
                            "exception_id": exc_id,
                            "action": "ADD_MISSING_PUNCH",
                            "parameters": {
                                "punch_type": "IN",
                                "proposed_timestamp": s_start,
                            },
                            "rationale": (
                                f"Closing punch exists without opening IN punch; proposing scheduled shift "
                                f"start ({s_start}) within policy bounds."
                            ),
                            "cited_rule_ids": [rule_id],
                            "evidence_punch_ids": [out_punches[0]["punch_id"]],
                            "confidence": 0.86,
                            "needs_human": False,
                        }
            return {
                "exception_id": exc_id,
                "action": "REQUEST_EMPLOYEE_CLARIFICATION",
                "parameters": {
                    "question_for_employee": (
                        f"Please confirm your arrival time and meal break timestamps for {work_date}."
                    )
                },
                "rationale": (
                    "Opening IN punch is missing and cannot be safely inferred without verifying "
                    "break or shift boundaries."
                ),
                "cited_rule_ids": [rule_id],
                "evidence_punch_ids": punch_ids[:1],
                "confidence": 0.50,
                "needs_human": True,
            }

        if rule_id == "R-DUP-PUNCH":
            for idx in range(1, len(punches)):
                p1, p2 = punches[idx - 1], punches[idx]
                if p1["punch_type"] == p2["punch_type"]:
                    return {
                        "exception_id": exc_id,
                        "action": "ADJUST_PUNCH",
                        "parameters": {
                            "target_punch_id": p2["punch_id"],
                            "mark_duplicate_superseded": True,
                        },
                        "rationale": (
                            f"Consecutive {p2['punch_type']} badge taps within duplicate window; "
                            f"marking second tap ({p2['punch_id']}) superseded while preserving audit record."
                        ),
                        "cited_rule_ids": [rule_id],
                        "evidence_punch_ids": [p1["punch_id"], p2["punch_id"]],
                        "confidence": 0.93,
                        "needs_human": False,
                    }

        if rule_id == "R-BREAK-MISSING":
            match = _EXPLICIT_BREAK_PATTERN.search(notes_text)
            if match and len(shifts) == 1 and len(punches) >= 2:
                b_start_hm, b_end_hm = match.group(1), match.group(2)
                b_start_iso = f"{work_date}T{b_start_hm if len(b_start_hm) == 5 else '0' + b_start_hm}:00"
                b_end_iso = f"{work_date}T{b_end_hm if len(b_end_hm) == 5 else '0' + b_end_hm}:00"
                b_dur = (parse_iso(b_end_iso) - parse_iso(b_start_iso)).total_seconds() / 60.0
                first_in_dt = parse_iso(punches[0]["timestamp"])
                last_out_dt = parse_iso(punches[-1]["timestamp"])
                if (
                    min_break_m <= b_dur <= (min_break_m + max_corr)
                    and first_in_dt < parse_iso(b_start_iso)
                    and parse_iso(b_end_iso) < last_out_dt
                ):
                    return {
                        "exception_id": exc_id,
                        "action": "INSERT_BREAK",
                        "parameters": {
                            "break_start": b_start_iso,
                            "break_end": b_end_iso,
                        },
                        "rationale": (
                            f"Employee note specifies missed meal-break punches ({b_start_hm}-{b_end_hm}); "
                            "proposing break insertion for manager verification."
                        ),
                        "cited_rule_ids": [rule_id],
                        "evidence_punch_ids": punch_ids,
                        "confidence": 0.78,
                        "needs_human": True,
                    }
            return {
                "exception_id": exc_id,
                "action": "REQUEST_EMPLOYEE_CLARIFICATION",
                "parameters": {
                    "question_for_employee": (
                        f"Did you take an uninterrupted {min_break_m}-minute meal break on {work_date}? "
                        "If yes, provide exact start/end times; if no, meal-break premium review applies."
                    )
                },
                "rationale": (
                    "Unpaid meal breaks must never be assumed without confirmation; asking employee "
                    "whether break was taken or missed."
                ),
                "cited_rule_ids": [rule_id],
                "evidence_punch_ids": punch_ids,
                "confidence": 0.84,
                "needs_human": True,
            }

        if rule_id == "R-UNAUTH-EARLY-LATE":
            if len(shifts) == 1 and punches:
                shift = shifts[0]
                s_start_dt = parse_iso(shift["scheduled_start"])
                s_end_dt = parse_iso(shift["scheduled_end"])
                first_in = next((p for p in punches if p["punch_type"] == "IN"), None)
                last_out = next((p for p in reversed(punches) if p["punch_type"] == "OUT"), None)
                # Only propose timestamp snap when within max_punch_correction_minutes AND pre-shift terminal note confirms non-worked wait
                if (
                    first_in
                    and "pre-shift" in notes_text.lower()
                    and 0 < abs((parse_iso(first_in["timestamp"]) - s_start_dt).total_seconds() / 60.0) <= max_corr
                    and (not last_out or abs((parse_iso(last_out["timestamp"]) - s_end_dt).total_seconds() / 60.0) <= 7)
                ):
                    return {
                        "exception_id": exc_id,
                        "action": "ADJUST_PUNCH",
                        "parameters": {
                            "target_punch_id": first_in["punch_id"],
                            "new_timestamp": shift["scheduled_start"],
                            "mark_duplicate_superseded": False,
                        },
                        "rationale": (
                            f"Employee confirmed non-working pre-shift badge within {max_corr}-minute "
                            f"correction cap; aligning IN punch to {shift['scheduled_start']}."
                        ),
                        "cited_rule_ids": [rule_id],
                        "evidence_punch_ids": [first_in["punch_id"]],
                        "confidence": 0.76,
                        "needs_human": True,
                    }
            return self._escalate_manager(
                exc_id,
                rule_id,
                punch_ids,
                "Early or late punch exceeds grace window; manager must confirm whether extra time was authorised work.",
                "Approve worked variance or document coaching; never deduct actually worked minutes.",
            )

        # R-OT-DAILY, R-OT-WEEKLY-RISK, R-SCHED-CONFLICT, R-REST-GAP
        reason_by_rule = {
            "R-OT-DAILY": (
                "Worked hours exceed daily overtime threshold; AI never alters worked overtime punches.",
                "Verify overtime authorisation and cost-center allocation.",
            ),
            "R-OT-WEEKLY-RISK": (
                "Projected weekly hours exceed 40h overtime threshold before payroll cutoff.",
                "Review remaining shifts or approve weekly overtime budget.",
            ),
            "R-SCHED-CONFLICT": (
                "Overlapping shifts detected on employee schedule.",
                "Reconcile conflicting shift assignments with department scheduler.",
            ),
            "R-REST-GAP": (
                "Minimum rest period between consecutive shifts was breached (clopening).",
                "Review rest-period compliance and applicable rest-shortfall pay rules.",
            ),
        }
        esc_reason, focus = reason_by_rule.get(
            rule_id,
            ("Policy exception requires human payroll/manager review.", "Inspect shift and punches."),
        )
        return self._escalate_manager(exc_id, rule_id, punch_ids, esc_reason, focus)

    @staticmethod
    def _escalate_manager(
        exc_id: str,
        rule_id: str,
        punch_ids: list[str],
        reason: str,
        focus: str,
    ) -> dict[str, Any]:
        return {
            "exception_id": exc_id,
            "action": "FLAG_FOR_MANAGER",
            "parameters": {
                "escalation_reason": reason,
                "recommended_review_focus": focus,
            },
            "rationale": f"{reason} Escalated for human review.",
            "cited_rule_ids": [rule_id],
            "evidence_punch_ids": punch_ids[:2] if punch_ids else [],
            "confidence": 0.85,
            "needs_human": True,
        }


def build_llm_client(
    settings: Settings | None = None,
    fault_mode: Optional[str] = None,
) -> LLMClient:
    cfg = settings or get_settings()
    if fault_mode is not None:
        return MockLLMClient(fault_mode=fault_mode)
    if cfg.llm_provider == "ollama":
        return OllamaClient(
            base_url=cfg.ollama_base_url,
            model=cfg.ollama_model,
            temperature=cfg.ollama_temperature,
            timeout_seconds=cfg.ollama_timeout_seconds,
        )
    return MockLLMClient()
