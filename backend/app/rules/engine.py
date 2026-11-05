"""Pure deterministic Time & Attendance Rules Engine (9 config-driven rules)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from app.config import PolicyDocument
from app.schemas.domain import PunchRecord, Severity, ShiftRecord

from .time_utils import (
    DayWorkSummary,
    compute_day_work_summary,
    compute_scheduled_net_hours,
    iso_week_dates,
    parse_iso,
)


@dataclass(frozen=True)
class TimecardEvaluationInput:
    employee_id: str
    work_date: str
    day_punches: list[PunchRecord]
    day_shifts: list[ShiftRecord]
    policy: PolicyDocument
    adjacent_shifts: list[ShiftRecord] = field(default_factory=list)
    previous_day_punches: list[PunchRecord] = field(default_factory=list)
    week_punches_by_date: dict[str, list[PunchRecord]] = field(default_factory=dict)
    week_shifts_by_date: dict[str, list[ShiftRecord]] = field(default_factory=dict)
    as_of: Optional[datetime] = None


@dataclass(frozen=True)
class RuleFinding:
    rule_id: str
    rule_name: str
    severity: Severity
    description: str
    evidence_punch_ids: list[str]
    evidence_summary: str
    details: dict[str, Any] = field(default_factory=dict)


def _make_finding(
    policy: PolicyDocument,
    rule_id: str,
    evidence_punch_ids: list[str],
    evidence_summary: str,
    details: dict[str, Any],
) -> RuleFinding:
    cfg = policy.rules[rule_id]
    return RuleFinding(
        rule_id=rule_id,
        rule_name=cfg.name,
        severity=Severity(cfg.severity),
        description=cfg.description,
        evidence_punch_ids=evidence_punch_ids,
        evidence_summary=evidence_summary,
        details=details,
    )


def check_dup_punch(inp: TimecardEvaluationInput, summary: DayWorkSummary) -> Optional[RuleFinding]:
    """R-DUP-PUNCH: Two consecutive active punches of the same type within <= dup_punch_minutes."""
    if "R-DUP-PUNCH" not in inp.policy.rules:
        return None
    threshold = inp.policy.parameters.dup_punch_minutes
    active = summary.active_punches
    for i in range(1, len(active)):
        p1, p2 = active[i - 1], active[i]
        if p1.punch_type == p2.punch_type:
            delta_min = (parse_iso(p2.timestamp) - parse_iso(p1.timestamp)).total_seconds() / 60.0
            if 0.0 <= delta_min <= float(threshold):
                return _make_finding(
                    inp.policy,
                    "R-DUP-PUNCH",
                    [p1.punch_id, p2.punch_id],
                    (
                        f"Duplicate {p2.punch_type.value} punches {round(delta_min, 2)} min apart "
                        f"({p1.timestamp} and {p2.timestamp}; threshold <= {threshold} min)."
                    ),
                    {
                        "duplicate_punch_id": p2.punch_id,
                        "primary_punch_id": p1.punch_id,
                        "delta_minutes": round(delta_min, 2),
                        "dup_punch_minutes": threshold,
                    },
                )
    return None


def check_missed_in(inp: TimecardEvaluationInput, summary: DayWorkSummary) -> Optional[RuleFinding]:
    """R-MISSED-IN: OUT or break punch recorded without a preceding open IN punch."""
    if "R-MISSED-IN" not in inp.policy.rules:
        return None
    if summary.orphan_non_in_punch is not None:
        orphan = summary.orphan_non_in_punch
        return _make_finding(
            inp.policy,
            "R-MISSED-IN",
            [orphan.punch_id],
            (
                f"Punch {orphan.punch_id} ({orphan.punch_type.value} at {orphan.timestamp}) "
                f"has no preceding IN punch on shift date {inp.work_date}."
            ),
            {
                "orphan_punch_id": orphan.punch_id,
                "orphan_punch_type": orphan.punch_type.value,
                "orphan_timestamp": orphan.timestamp,
            },
        )
    return None


def check_missed_out(inp: TimecardEvaluationInput, summary: DayWorkSummary) -> Optional[RuleFinding]:
    """R-MISSED-OUT: Open IN (or unclosed break) without closing OUT after shift completion."""
    if "R-MISSED-OUT" not in inp.policy.rules:
        return None
    if not summary.has_unclosed_in or summary.open_in_punch is None:
        return None

    # If evaluated mid-shift with explicit `as_of`, allow shift to finish + grace_minutes first
    if inp.as_of is not None and inp.day_shifts:
        latest_end = max(parse_iso(s.scheduled_end) for s in inp.day_shifts)
        cutoff = latest_end + timedelta(minutes=inp.policy.parameters.grace_minutes)
        if inp.as_of <= cutoff:
            return None

    open_p = summary.open_in_punch
    return _make_finding(
        inp.policy,
        "R-MISSED-OUT",
        [open_p.punch_id],
        (
            f"Open {open_p.punch_type.value} punch {open_p.punch_id} at {open_p.timestamp} "
            f"has no matching OUT punch for work date {inp.work_date}."
        ),
        {
            "open_punch_id": open_p.punch_id,
            "open_punch_type": open_p.punch_type.value,
            "open_timestamp": open_p.timestamp,
        },
    )


def check_sched_conflict(
    inp: TimecardEvaluationInput, summary: DayWorkSummary
) -> Optional[RuleFinding]:
    """R-SCHED-CONFLICT: Overlapping or double-booked shifts (including cross-midnight overlaps)."""
    if "R-SCHED-CONFLICT" not in inp.policy.rules:
        return None

    day_shifts = list(inp.day_shifts)
    other_shifts = [
        s for s in inp.adjacent_shifts if all(s.shift_id != ds.shift_id for ds in day_shifts)
    ]

    for idx, s1 in enumerate(day_shifts):
        s1_start = parse_iso(s1.scheduled_start)
        s1_end = parse_iso(s1.scheduled_end)
        comparisons = day_shifts[idx + 1 :] + other_shifts
        for s2 in comparisons:
            s2_start = parse_iso(s2.scheduled_start)
            s2_end = parse_iso(s2.scheduled_end)
            # Strict overlap: touching endpoints (12:00 and 12:00) do NOT conflict
            if s1_start < s2_end and s2_start < s1_end:
                ev_ids = [p.punch_id for p in summary.active_punches]
                return _make_finding(
                    inp.policy,
                    "R-SCHED-CONFLICT",
                    ev_ids,
                    (
                        f"Overlapping shifts {s1.shift_id} ({s1.scheduled_start} -> {s1.scheduled_end}) "
                        f"and {s2.shift_id} ({s2.scheduled_start} -> {s2.scheduled_end})."
                    ),
                    {
                        "shift_a_id": s1.shift_id,
                        "shift_b_id": s2.shift_id,
                        "shift_a_window": [s1.scheduled_start, s1.scheduled_end],
                        "shift_b_window": [s2.scheduled_start, s2.scheduled_end],
                    },
                )
    return None


def check_unauth_early_late(
    inp: TimecardEvaluationInput, summary: DayWorkSummary, has_sched_conflict: bool
) -> Optional[RuleFinding]:
    """R-UNAUTH-EARLY-LATE: Clock-in or clock-out deviates strictly more than grace_minutes."""
    if "R-UNAUTH-EARLY-LATE" not in inp.policy.rules:
        return None
    if has_sched_conflict or len(inp.day_shifts) != 1:
        return None

    shift = inp.day_shifts[0]
    s_start = parse_iso(shift.scheduled_start)
    s_end = parse_iso(shift.scheduled_end)
    grace = float(inp.policy.parameters.grace_minutes)

    breaches: list[str] = []
    ev_ids: list[str] = []
    details: dict[str, Any] = {"grace_minutes": inp.policy.parameters.grace_minutes}

    if summary.first_in is not None:
        in_dt = parse_iso(summary.first_in.timestamp)
        diff_start_min = (in_dt - s_start).total_seconds() / 60.0
        if abs(diff_start_min) > grace:
            direction = "late" if diff_start_min > 0 else "early"
            breaches.append(
                f"clock-in {round(abs(diff_start_min), 2)} min {direction} "
                f"(actual {summary.first_in.timestamp} vs scheduled {shift.scheduled_start})"
            )
            ev_ids.append(summary.first_in.punch_id)
            details["in_deviation_minutes"] = round(diff_start_min, 2)

    if summary.last_out is not None and not summary.has_unclosed_in:
        out_dt = parse_iso(summary.last_out.timestamp)
        diff_end_min = (out_dt - s_end).total_seconds() / 60.0
        if abs(diff_end_min) > grace:
            direction = "late" if diff_end_min > 0 else "early"
            breaches.append(
                f"clock-out {round(abs(diff_end_min), 2)} min {direction} "
                f"(actual {summary.last_out.timestamp} vs scheduled {shift.scheduled_end})"
            )
            if summary.last_out.punch_id not in ev_ids:
                ev_ids.append(summary.last_out.punch_id)
            details["out_deviation_minutes"] = round(diff_end_min, 2)

    if not breaches:
        return None

    return _make_finding(
        inp.policy,
        "R-UNAUTH-EARLY-LATE",
        ev_ids,
        f"Punch outside {int(grace)}-min grace window: " + "; ".join(breaches) + ".",
        details,
    )


def check_break_missing(
    inp: TimecardEvaluationInput, summary: DayWorkSummary
) -> Optional[RuleFinding]:
    """R-BREAK-MISSING: Worked > break_after_hours with < min_break_minutes recorded break."""
    if "R-BREAK-MISSING" not in inp.policy.rules:
        return None
    break_after = inp.policy.parameters.break_after_hours
    min_break = float(inp.policy.parameters.min_break_minutes)

    # Gross shift engagement = net worked hours + recorded break hours
    total_shift_engagement_hours = summary.net_worked_hours + (summary.break_minutes / 60.0)
    if summary.net_worked_hours > break_after and summary.break_minutes < min_break:
        ev_ids = [p.punch_id for p in summary.active_punches]
        return _make_finding(
            inp.policy,
            "R-BREAK-MISSING",
            ev_ids,
            (
                f"Worked {round(summary.net_worked_hours, 2)}h (> {break_after}h limit) with "
                f"{round(summary.break_minutes, 1)} min break recorded (minimum {int(min_break)} min required)."
            ),
            {
                "net_worked_hours": round(summary.net_worked_hours, 2),
                "total_engagement_hours": round(total_shift_engagement_hours, 2),
                "recorded_break_minutes": round(summary.break_minutes, 1),
                "required_break_minutes": int(min_break),
            },
        )
    return None


def check_ot_daily(inp: TimecardEvaluationInput, summary: DayWorkSummary) -> Optional[RuleFinding]:
    """R-OT-DAILY: Net worked hours on work_date strictly exceed max_daily_hours."""
    if "R-OT-DAILY" not in inp.policy.rules:
        return None
    max_daily = inp.policy.parameters.max_daily_hours
    if summary.net_worked_hours > max_daily:
        ot_hours = round(summary.net_worked_hours - max_daily, 2)
        ev_ids = [p.punch_id for p in summary.active_punches]
        return _make_finding(
            inp.policy,
            "R-OT-DAILY",
            ev_ids,
            (
                f"Net daily worked hours {round(summary.net_worked_hours, 2)}h exceed "
                f"max_daily_hours ({max_daily}h) by {ot_hours}h."
            ),
            {
                "net_worked_hours": round(summary.net_worked_hours, 2),
                "max_daily_hours": max_daily,
                "daily_ot_hours": ot_hours,
            },
        )
    return None


def check_ot_weekly_risk(
    inp: TimecardEvaluationInput, summary: DayWorkSummary
) -> Optional[RuleFinding]:
    """R-OT-WEEKLY-RISK: Actual week hours + remaining scheduled hours > weekly_ot_threshold_hours."""
    if "R-OT-WEEKLY-RISK" not in inp.policy.rules:
        return None
    if summary.net_worked_hours <= 0.0:
        return None

    week_dates = iso_week_dates(inp.work_date)
    worked_total = 0.0
    remaining_scheduled = 0.0

    for d in week_dates:
        if d == inp.work_date:
            worked_total += summary.net_worked_hours
        else:
            d_punches = inp.week_punches_by_date.get(d, [])
            if d_punches:
                d_sum = compute_day_work_summary(d_punches, inp.policy.parameters.dup_punch_minutes)
                worked_total += d_sum.net_worked_hours
            elif d > inp.work_date:
                d_shifts = inp.week_shifts_by_date.get(d, [])
                remaining_scheduled += compute_scheduled_net_hours(d_shifts)

    projected = round(worked_total + remaining_scheduled, 4)
    threshold = inp.policy.parameters.weekly_ot_threshold_hours
    if projected > threshold:
        ev_ids = [p.punch_id for p in summary.active_punches]
        excess = round(projected - threshold, 2)
        return _make_finding(
            inp.policy,
            "R-OT-WEEKLY-RISK",
            ev_ids,
            (
                f"Projected weekly hours {round(projected, 2)}h "
                f"({round(worked_total, 2)}h worked + {round(remaining_scheduled, 2)}h remaining scheduled) "
                f"exceed {threshold}h weekly threshold by {excess}h."
            ),
            {
                "worked_week_hours": round(worked_total, 2),
                "remaining_scheduled_hours": round(remaining_scheduled, 2),
                "projected_weekly_hours": round(projected, 2),
                "weekly_ot_threshold_hours": threshold,
                "projected_excess_hours": excess,
            },
        )
    return None


def check_rest_gap(inp: TimecardEvaluationInput, summary: DayWorkSummary) -> Optional[RuleFinding]:
    """R-REST-GAP: Rest between previous shift OUT and current shift IN < min_rest_gap_hours."""
    if "R-REST-GAP" not in inp.policy.rules:
        return None
    if summary.first_in is None or not inp.previous_day_punches:
        return None

    prev_summary = compute_day_work_summary(
        inp.previous_day_punches, inp.policy.parameters.dup_punch_minutes
    )
    if prev_summary.last_out is None:
        return None

    prev_out_dt = parse_iso(prev_summary.last_out.timestamp)
    curr_in_dt = parse_iso(summary.first_in.timestamp)
    gap_hours = (curr_in_dt - prev_out_dt).total_seconds() / 3600.0
    min_gap = inp.policy.parameters.min_rest_gap_hours

    if 0.0 <= gap_hours < min_gap:
        return _make_finding(
            inp.policy,
            "R-REST-GAP",
            [summary.first_in.punch_id],
            (
                f"Rest gap between previous clock-out ({prev_summary.last_out.timestamp}) and "
                f"current clock-in ({summary.first_in.timestamp}) is {round(gap_hours, 2)}h "
                f"(< {min_gap}h minimum)."
            ),
            {
                "rest_gap_hours": round(gap_hours, 2),
                "min_rest_gap_hours": min_gap,
                "previous_out_punch_id": prev_summary.last_out.punch_id,
                "previous_out_timestamp": prev_summary.last_out.timestamp,
                "current_in_punch_id": summary.first_in.punch_id,
                "current_in_timestamp": summary.first_in.timestamp,
            },
        )
    return None


def evaluate_timecard_rules(inp: TimecardEvaluationInput) -> list[RuleFinding]:
    """Evaluate all 9 configured policy rules deterministically. Pure function."""
    summary = compute_day_work_summary(
        inp.day_punches,
        dup_punch_minutes=inp.policy.parameters.dup_punch_minutes,
    )

    findings: list[RuleFinding] = []

    sched_conflict = check_sched_conflict(inp, summary)
    if sched_conflict:
        findings.append(sched_conflict)

    for checker in (
        check_dup_punch,
        check_missed_in,
        check_missed_out,
    ):
        res = checker(inp, summary)
        if res:
            findings.append(res)

    early_late = check_unauth_early_late(
        inp, summary, has_sched_conflict=sched_conflict is not None
    )
    if early_late:
        findings.append(early_late)

    for checker in (
        check_break_missing,
        check_ot_daily,
        check_ot_weekly_risk,
        check_rest_gap,
    ):
        res = checker(inp, summary)
        if res:
            findings.append(res)

    return findings
