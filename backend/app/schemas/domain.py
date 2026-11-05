"""Core domain enums and timecard entities."""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class Role(str, Enum):
    EMPLOYEE = "employee"
    MANAGER = "manager"
    PAYROLL_ADMIN = "payroll_admin"


class PunchType(str, Enum):
    IN = "IN"
    OUT = "OUT"
    BREAK_START = "BREAK_START"
    BREAK_END = "BREAK_END"


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


SEVERITY_RANK: dict[str, int] = {
    Severity.CRITICAL.value: 0,
    Severity.HIGH.value: 1,
    Severity.MEDIUM.value: 2,
    Severity.LOW.value: 3,
}


class ExceptionStatus(str, Enum):
    OPEN = "OPEN"
    PROPOSED = "PROPOSED"
    PENDING_SECOND_APPROVAL = "PENDING_SECOND_APPROVAL"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"
    REJECTED = "REJECTED"


class ProposalSource(str, Enum):
    AI = "AI"
    FALLBACK = "FALLBACK"


class ActionType(str, Enum):
    ADD_MISSING_PUNCH = "ADD_MISSING_PUNCH"
    ADJUST_PUNCH = "ADJUST_PUNCH"
    INSERT_BREAK = "INSERT_BREAK"
    REQUEST_EMPLOYEE_CLARIFICATION = "REQUEST_EMPLOYEE_CLARIFICATION"
    FLAG_FOR_MANAGER = "FLAG_FOR_MANAGER"
    NO_CHANGE = "NO_CHANGE"


class DecisionType(str, Enum):
    APPROVE = "APPROVE"
    EDIT = "EDIT"
    REJECT = "REJECT"


class BadgeType(str, Enum):
    AI = "AI"
    FALLBACK = "FALLBACK"
    ESCALATED = "ESCALATED"
    NEEDS_2ND_APPROVAL = "NEEDS_2ND_APPROVAL"


class EmployeeRecord(BaseModel):
    """Employee record in mock HCM store. Note: full_name is NEVER sent to the LLM."""

    model_config = ConfigDict(extra="forbid")

    employee_id: str
    full_name: str
    department: str
    role_title: str
    hourly_rate: float = Field(gt=0)


class ShiftRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shift_id: str
    employee_id: str
    work_date: str = Field(description="Logical shift anchor date (YYYY-MM-DD)")
    scheduled_start: str = Field(description="ISO-8601 local timestamp")
    scheduled_end: str = Field(description="ISO-8601 local timestamp (may cross midnight)")
    scheduled_break_minutes: int = Field(default=30, ge=0)


class PunchRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    punch_id: str
    employee_id: str
    work_date: str = Field(description="Logical shift anchor date (YYYY-MM-DD)")
    punch_type: PunchType
    timestamp: str = Field(description="ISO-8601 local timestamp")
    note: Optional[str] = Field(default=None, max_length=500)
    source: str = Field(default="CLOCK_TERMINAL")
    is_superseded: bool = Field(default=False)
