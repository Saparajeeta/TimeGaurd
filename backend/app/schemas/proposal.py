"""Governed Proposal schema (Pydantic v2 + exported JSON Schema)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .domain import ActionType, PunchType


def _parse_iso_dt(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp '{value}': {exc}") from exc


class AddMissingPunchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    punch_type: PunchType
    proposed_timestamp: str = Field(description="ISO-8601 timestamp for the missing punch")

    @field_validator("proposed_timestamp")
    @classmethod
    def validate_ts(cls, v: str) -> str:
        _parse_iso_dt(v)
        return v.strip()


class AdjustPunchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_punch_id: str = Field(min_length=1)
    new_timestamp: Optional[str] = Field(default=None, description="Adjusted ISO-8601 timestamp")
    mark_duplicate_superseded: bool = Field(
        default=False,
        description="Mark an accidental duplicate badge punch as superseded without deleting raw audit history",
    )

    @field_validator("new_timestamp")
    @classmethod
    def validate_new_ts(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            _parse_iso_dt(v)
            return v.strip()
        return None

    @model_validator(mode="after")
    def validate_some_adjustment(self) -> "AdjustPunchParams":
        if self.new_timestamp is None and not self.mark_duplicate_superseded:
            raise ValueError(
                "ADJUST_PUNCH requires either new_timestamp or mark_duplicate_superseded=true"
            )
        return self


class InsertBreakParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    break_start: str = Field(description="ISO-8601 meal break start timestamp")
    break_end: str = Field(description="ISO-8601 meal break end timestamp")

    @model_validator(mode="after")
    def validate_break_order(self) -> "InsertBreakParams":
        start_dt = _parse_iso_dt(self.break_start)
        end_dt = _parse_iso_dt(self.break_end)
        if end_dt <= start_dt:
            raise ValueError("break_end must be strictly after break_start")
        return self


class RequestClarificationParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_for_employee: str = Field(min_length=5, max_length=300)


class FlagForManagerParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    escalation_reason: str = Field(min_length=5, max_length=300)
    recommended_review_focus: str = Field(min_length=3, max_length=200)


class NoChangeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    justification: str = Field(min_length=3, max_length=200)


ProposalParameters = Union[
    AddMissingPunchParams,
    AdjustPunchParams,
    InsertBreakParams,
    RequestClarificationParams,
    FlagForManagerParams,
    NoChangeParams,
]

ACTION_PARAM_MAP: dict[ActionType, type[BaseModel]] = {
    ActionType.ADD_MISSING_PUNCH: AddMissingPunchParams,
    ActionType.ADJUST_PUNCH: AdjustPunchParams,
    ActionType.INSERT_BREAK: InsertBreakParams,
    ActionType.REQUEST_EMPLOYEE_CLARIFICATION: RequestClarificationParams,
    ActionType.FLAG_FOR_MANAGER: FlagForManagerParams,
    ActionType.NO_CHANGE: NoChangeParams,
}


class Proposal(BaseModel):
    """Structured proposal emitted by LLMClient or Fallback generator."""

    model_config = ConfigDict(extra="forbid")

    exception_id: str = Field(min_length=1)
    action: ActionType
    parameters: ProposalParameters
    rationale: str = Field(
        min_length=3,
        max_length=600,
        description="Plain-English explanation, maximum 60 words.",
    )
    cited_rule_ids: list[str] = Field(default_factory=list)
    evidence_punch_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    needs_human: bool

    @model_validator(mode="before")
    @classmethod
    def coerce_parameters_by_action(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw_action = data.get("action")
        raw_params = data.get("parameters")
        if raw_action is not None and isinstance(raw_params, dict):
            try:
                action_enum = ActionType(raw_action)
            except ValueError:
                return data
            param_cls = ACTION_PARAM_MAP[action_enum]
            coerced = dict(data)
            coerced["parameters"] = param_cls.model_validate(raw_params)
            return coerced
        return data

    @field_validator("rationale")
    @classmethod
    def check_rationale_word_limit(cls, v: str) -> str:
        cleaned = " ".join(v.strip().split())
        if not cleaned:
            raise ValueError("rationale must not be empty")
        word_count = len(cleaned.split(" "))
        if word_count > 60:
            raise ValueError(f"rationale exceeds 60-word limit ({word_count} words)")
        return cleaned

    @model_validator(mode="after")
    def verify_action_matches_parameters(self) -> "Proposal":
        expected_cls = ACTION_PARAM_MAP[self.action]
        if not isinstance(self.parameters, expected_cls):
            raise ValueError(
                f"parameters type {type(self.parameters).__name__} does not match action {self.action.value}"
            )
        return self
