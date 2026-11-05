"""Pure timecard simulation helper: applies a Proposal to a copy of punches without DB mutation."""

from __future__ import annotations

from app.rules.time_utils import parse_iso
from app.schemas.domain import ActionType, PunchRecord, PunchType
from app.schemas.proposal import (
    AddMissingPunchParams,
    AdjustPunchParams,
    InsertBreakParams,
    Proposal,
)


def apply_proposal_to_punches(
    day_punches: list[PunchRecord],
    proposal: Proposal,
    *,
    employee_id: str,
    work_date: str,
    id_prefix: str = "SIM",
) -> list[PunchRecord]:
    """Return a fresh list of PunchRecords reflecting `proposal` applied to `day_punches`."""
    copied = [p.model_copy(deep=True) for p in day_punches]

    if proposal.action == ActionType.ADD_MISSING_PUNCH:
        assert isinstance(proposal.parameters, AddMissingPunchParams)
        copied.append(
            PunchRecord(
                punch_id=f"{id_prefix}-ADD-1",
                employee_id=employee_id,
                work_date=work_date,
                punch_type=proposal.parameters.punch_type,
                timestamp=proposal.parameters.proposed_timestamp,
                note=None,
                source="APPROVED_AI_PROPOSAL",
                is_superseded=False,
            )
        )

    elif proposal.action == ActionType.ADJUST_PUNCH:
        assert isinstance(proposal.parameters, AdjustPunchParams)
        target_id = proposal.parameters.target_punch_id
        for idx, p in enumerate(copied):
            if p.punch_id == target_id:
                updated_ts = (
                    proposal.parameters.new_timestamp
                    if proposal.parameters.new_timestamp is not None
                    else p.timestamp
                )
                updated_superseded = (
                    True if proposal.parameters.mark_duplicate_superseded else p.is_superseded
                )
                copied[idx] = p.model_copy(
                    update={
                        "timestamp": updated_ts,
                        "is_superseded": updated_superseded,
                        "source": "APPROVED_ADJUSTMENT",
                    }
                )
                break

    elif proposal.action == ActionType.INSERT_BREAK:
        assert isinstance(proposal.parameters, InsertBreakParams)
        copied.append(
            PunchRecord(
                punch_id=f"{id_prefix}-BRK-S",
                employee_id=employee_id,
                work_date=work_date,
                punch_type=PunchType.BREAK_START,
                timestamp=proposal.parameters.break_start,
                note=None,
                source="APPROVED_BREAK_INSERT",
                is_superseded=False,
            )
        )
        copied.append(
            PunchRecord(
                punch_id=f"{id_prefix}-BRK-E",
                employee_id=employee_id,
                work_date=work_date,
                punch_type=PunchType.BREAK_END,
                timestamp=proposal.parameters.break_end,
                note=None,
                source="APPROVED_BREAK_INSERT",
                is_superseded=False,
            )
        )

    # REQUEST_EMPLOYEE_CLARIFICATION, FLAG_FOR_MANAGER, NO_CHANGE leave punches untouched
    copied.sort(key=lambda p: (parse_iso(p.timestamp), p.punch_id))
    return copied
