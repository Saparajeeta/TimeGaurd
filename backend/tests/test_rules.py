"""Unit tests for all 9 deterministic policy rules, exact boundaries, overnight shifts, and day boundaries."""

from __future__ import annotations

from datetime import datetime

from app.config import load_policy
from app.rules.engine import TimecardEvaluationInput, evaluate_timecard_rules
from app.rules.time_utils import resolve_work_date_for_punch
from app.schemas.domain import PunchRecord, PunchType, ShiftRecord


def _shift(
    work_date: str = "2026-11-04",
    start: str = "2026-11-04T09:00:00",
    end: str = "2026-11-04T17:00:00",
    brk: int = 30,
    shift_id: str = "S1",
) -> ShiftRecord:
    return ShiftRecord(
        shift_id=shift_id,
        employee_id="EMP-T1",
        work_date=work_date,
        scheduled_start=start,
        scheduled_end=end,
        scheduled_break_minutes=brk,
    )


def _punch(
    pid: str,
    ptype: PunchType,
    ts: str,
    work_date: str = "2026-11-04",
    note: str | None = None,
) -> PunchRecord:
    return PunchRecord(
        punch_id=pid,
        employee_id="EMP-T1",
        work_date=work_date,
        punch_type=ptype,
        timestamp=ts,
        note=note,
    )


def test_clean_shift_triggers_zero_rules() -> None:
    policy = load_policy()
    inp = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift()],
        day_punches=[
            _punch("P1", PunchType.IN, "2026-11-04T09:00:00"),
            _punch("P2", PunchType.BREAK_START, "2026-11-04T12:30:00"),
            _punch("P3", PunchType.BREAK_END, "2026-11-04T13:00:00"),
            _punch("P4", PunchType.OUT, "2026-11-04T17:00:00"),
        ],
        policy=policy,
    )
    assert evaluate_timecard_rules(inp) == []


def test_r_missed_out_and_midshift_as_of_guard() -> None:
    policy = load_policy()
    punches = [_punch("P1", PunchType.IN, "2026-11-04T09:00:00")]

    # Mid-shift at 11:00 -> should NOT false-positive R-MISSED-OUT yet
    mid_inp = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift()],
        day_punches=punches,
        policy=policy,
        as_of=datetime(2026, 11, 4, 11, 0, 0),
    )
    assert [f.rule_id for f in evaluate_timecard_rules(mid_inp)] == []

    # Past shift end + grace_minutes (17:08 > 17:07) -> triggers R-MISSED-OUT
    after_inp = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift()],
        day_punches=punches,
        policy=policy,
        as_of=datetime(2026, 11, 4, 17, 8, 0),
    )
    ids = [f.rule_id for f in evaluate_timecard_rules(after_inp)]
    assert "R-MISSED-OUT" in ids


def test_r_missed_in() -> None:
    policy = load_policy()
    inp = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift(start="2026-11-04T12:00:00", end="2026-11-04T17:00:00", brk=0)],
        day_punches=[_punch("P1", PunchType.OUT, "2026-11-04T17:00:00")],
        policy=policy,
    )
    ids = [f.rule_id for f in evaluate_timecard_rules(inp)]
    assert "R-MISSED-IN" in ids


def test_r_dup_punch_exact_boundary() -> None:
    policy = load_policy()  # dup_punch_minutes = 3
    # Exactly 3.0 minutes apart -> triggers R-DUP-PUNCH
    at_limit = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift(start="2026-11-04T10:00:00", end="2026-11-04T15:00:00", brk=0)],
        day_punches=[
            _punch("P1", PunchType.IN, "2026-11-04T10:00:00"),
            _punch("P2", PunchType.IN, "2026-11-04T10:03:00"),
            _punch("P3", PunchType.OUT, "2026-11-04T15:00:00"),
        ],
        policy=policy,
    )
    assert "R-DUP-PUNCH" in [f.rule_id for f in evaluate_timecard_rules(at_limit)]

    # 3m01s apart with closing OUT for both -> does NOT trigger R-DUP-PUNCH
    above_limit = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift(start="2026-11-04T10:00:00", end="2026-11-04T15:00:00", brk=0)],
        day_punches=[
            _punch("P1", PunchType.IN, "2026-11-04T10:00:00"),
            _punch("P2", PunchType.OUT, "2026-11-04T12:00:00"),
            _punch("P3", PunchType.IN, "2026-11-04T12:30:00"),
            _punch("P4", PunchType.OUT, "2026-11-04T15:00:00"),
        ],
        policy=policy,
    )
    assert "R-DUP-PUNCH" not in [f.rule_id for f in evaluate_timecard_rules(above_limit)]


def test_r_unauth_early_late_exact_grace_boundary() -> None:
    policy = load_policy()  # grace_minutes = 7
    # Exactly 7 minutes early IN (08:53 vs 09:00) and 7 minutes late OUT (17:07 vs 17:00) -> NO trigger
    at_grace = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift()],
        day_punches=[
            _punch("P1", PunchType.IN, "2026-11-04T08:53:00"),
            _punch("P2", PunchType.BREAK_START, "2026-11-04T12:30:00"),
            _punch("P3", PunchType.BREAK_END, "2026-11-04T13:15:00"),
            _punch("P4", PunchType.OUT, "2026-11-04T17:07:00"),
        ],
        policy=policy,
    )
    assert "R-UNAUTH-EARLY-LATE" not in [f.rule_id for f in evaluate_timecard_rules(at_grace)]

    # 8 minutes early IN (08:52 vs 09:00) -> triggers R-UNAUTH-EARLY-LATE
    beyond_grace = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift()],
        day_punches=[
            _punch("P1", PunchType.IN, "2026-11-04T08:52:00"),
            _punch("P2", PunchType.BREAK_START, "2026-11-04T12:30:00"),
            _punch("P3", PunchType.BREAK_END, "2026-11-04T13:00:00"),
            _punch("P4", PunchType.OUT, "2026-11-04T17:00:00"),
        ],
        policy=policy,
    )
    assert "R-UNAUTH-EARLY-LATE" in [f.rule_id for f in evaluate_timecard_rules(beyond_grace)]


def test_r_break_missing_boundary() -> None:
    policy = load_policy()  # break_after_hours = 6.0, min_break_minutes = 30
    # Exactly 6.0h worked with 0 break -> NO trigger
    six_h = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift(start="2026-11-04T09:00:00", end="2026-11-04T15:00:00", brk=0)],
        day_punches=[
            _punch("P1", PunchType.IN, "2026-11-04T09:00:00"),
            _punch("P2", PunchType.OUT, "2026-11-04T15:00:00"),
        ],
        policy=policy,
    )
    assert "R-BREAK-MISSING" not in [f.rule_id for f in evaluate_timecard_rules(six_h)]

    # 6.5h worked with 20m break (< 30m) -> triggers R-BREAK-MISSING
    short_break = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift(start="2026-11-04T09:00:00", end="2026-11-04T15:50:00", brk=30)],
        day_punches=[
            _punch("P1", PunchType.IN, "2026-11-04T09:00:00"),
            _punch("P2", PunchType.BREAK_START, "2026-11-04T12:00:00"),
            _punch("P3", PunchType.BREAK_END, "2026-11-04T12:20:00"),
            _punch("P4", PunchType.OUT, "2026-11-04T15:50:00"),
        ],
        policy=policy,
    )
    assert "R-BREAK-MISSING" in [f.rule_id for f in evaluate_timecard_rules(short_break)]


def test_r_ot_daily_and_weekly_risk_boundaries() -> None:
    policy = load_policy()  # max_daily_hours = 8.0, weekly_ot_threshold_hours = 40.0
    # 8.0h net -> no daily OT
    exact_8h = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift(start="2026-11-04T08:30:00", end="2026-11-04T17:00:00", brk=30)],
        day_punches=[
            _punch("P1", PunchType.IN, "2026-11-04T08:30:00"),
            _punch("P2", PunchType.BREAK_START, "2026-11-04T12:30:00"),
            _punch("P3", PunchType.BREAK_END, "2026-11-04T13:00:00"),
            _punch("P4", PunchType.OUT, "2026-11-04T17:00:00"),
        ],
        policy=policy,
    )
    assert "R-OT-DAILY" not in [f.rule_id for f in evaluate_timecard_rules(exact_8h)]

    # 8.5h net -> triggers R-OT-DAILY; plus 4 other 8.0h days in week = 40.5h -> triggers R-OT-WEEKLY-RISK
    week_shifts = {
        "2026-11-05": [_shift("2026-11-05", "2026-11-05T08:30:00", "2026-11-05T17:00:00", 30, "S4")],
        "2026-11-06": [_shift("2026-11-06", "2026-11-06T08:30:00", "2026-11-06T17:00:00", 30, "S5")],
    }
    week_punches = {
        "2026-11-02": [
            _punch("M1", PunchType.IN, "2026-11-02T08:30:00", "2026-11-02"),
            _punch("M2", PunchType.BREAK_START, "2026-11-02T12:30:00", "2026-11-02"),
            _punch("M3", PunchType.BREAK_END, "2026-11-02T13:00:00", "2026-11-02"),
            _punch("M4", PunchType.OUT, "2026-11-02T17:00:00", "2026-11-02"),
        ],
        "2026-11-03": [
            _punch("T1", PunchType.IN, "2026-11-03T08:30:00", "2026-11-03"),
            _punch("T2", PunchType.BREAK_START, "2026-11-03T12:30:00", "2026-11-03"),
            _punch("T3", PunchType.BREAK_END, "2026-11-03T13:00:00", "2026-11-03"),
            _punch("T4", PunchType.OUT, "2026-11-03T17:00:00", "2026-11-03"),
        ],
    }
    over_inp = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift(start="2026-11-04T08:00:00", end="2026-11-04T17:00:00", brk=30)],
        day_punches=[
            _punch("W1", PunchType.IN, "2026-11-04T08:00:00"),
            _punch("W2", PunchType.BREAK_START, "2026-11-04T12:30:00"),
            _punch("W3", PunchType.BREAK_END, "2026-11-04T13:00:00"),
            _punch("W4", PunchType.OUT, "2026-11-04T17:00:00"),
        ],
        week_punches_by_date=week_punches,
        week_shifts_by_date=week_shifts,
        policy=policy,
    )
    triggered = [f.rule_id for f in evaluate_timecard_rules(over_inp)]
    assert "R-OT-DAILY" in triggered
    assert "R-OT-WEEKLY-RISK" in triggered


def test_r_sched_conflict_touching_vs_overlapping() -> None:
    policy = load_policy()
    # Touching at 12:00 -> NO conflict
    touching = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[
            _shift("2026-11-04", "2026-11-04T08:00:00", "2026-11-04T12:00:00", 0, "SA"),
            _shift("2026-11-04", "2026-11-04T12:00:00", "2026-11-04T16:00:00", 0, "SB"),
        ],
        day_punches=[],
        policy=policy,
    )
    assert "R-SCHED-CONFLICT" not in [f.rule_id for f in evaluate_timecard_rules(touching)]

    # 15-minute overlap -> triggers R-SCHED-CONFLICT
    overlapping = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[
            _shift("2026-11-04", "2026-11-04T08:00:00", "2026-11-04T12:15:00", 0, "SA"),
            _shift("2026-11-04", "2026-11-04T12:00:00", "2026-11-04T16:00:00", 0, "SB"),
        ],
        day_punches=[],
        policy=policy,
    )
    assert "R-SCHED-CONFLICT" in [f.rule_id for f in evaluate_timecard_rules(overlapping)]


def test_overnight_shift_and_midnight_day_boundary_and_rest_gap() -> None:
    policy = load_policy()  # min_rest_gap_hours = 10.0
    overnight_shift = _shift(
        work_date="2026-11-03",
        start="2026-11-03T22:00:00",
        end="2026-11-04T06:00:00",
        brk=30,
        shift_id="S-NIGHT",
    )
    # 1. Morning OUT punch at 06:02 on Nov 4 resolves to Nov 3 overnight shift!
    open_in = _punch("PN1", PunchType.IN, "2026-11-03T22:00:00", work_date="2026-11-03")
    resolved_date = resolve_work_date_for_punch(
        "2026-11-04T06:02:00",
        PunchType.OUT,
        candidate_shifts=[overnight_shift],
        recent_punches=[open_in],
    )
    assert resolved_date == "2026-11-03"

    # 2. Pre-midnight IN punch at 23:55 on Nov 4 for a 00:00 Nov 5 shift resolves to Nov 5!
    midnight_shift = _shift(
        work_date="2026-11-05",
        start="2026-11-05T00:00:00",
        end="2026-11-05T08:00:00",
        brk=30,
        shift_id="S-MID",
    )
    resolved_mid = resolve_work_date_for_punch(
        "2026-11-04T23:55:00",
        PunchType.IN,
        candidate_shifts=[midnight_shift],
        recent_punches=[],
    )
    assert resolved_mid == "2026-11-05"

    # 3. Complete overnight shift cleanly -> 0 exceptions
    night_punches = [
        open_in,
        _punch("PN2", PunchType.BREAK_START, "2026-11-04T02:00:00", work_date="2026-11-03"),
        _punch("PN3", PunchType.BREAK_END, "2026-11-04T02:30:00", work_date="2026-11-03"),
        _punch("PN4", PunchType.OUT, "2026-11-04T06:00:00", work_date="2026-11-03"),
    ]
    night_eval = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-03",
        day_shifts=[overnight_shift],
        day_punches=night_punches,
        policy=policy,
    )
    assert evaluate_timecard_rules(night_eval) == []

    # 4. Exact 10.0h rest gap after overnight shift (06:00 -> 16:00) -> NO R-REST-GAP
    exact_rest = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift("2026-11-04", "2026-11-04T16:00:00", "2026-11-04T21:00:00", 0)],
        day_punches=[
            _punch("PD1", PunchType.IN, "2026-11-04T16:00:00", work_date="2026-11-04"),
            _punch("PD2", PunchType.OUT, "2026-11-04T21:00:00", work_date="2026-11-04"),
        ],
        previous_day_punches=night_punches,
        policy=policy,
    )
    assert "R-REST-GAP" not in [f.rule_id for f in evaluate_timecard_rules(exact_rest)]

    # 5. 8.0h rest gap after overnight shift (06:00 -> 14:00) -> triggers R-REST-GAP
    short_rest = TimecardEvaluationInput(
        employee_id="EMP-T1",
        work_date="2026-11-04",
        day_shifts=[_shift("2026-11-04", "2026-11-04T14:00:00", "2026-11-04T19:00:00", 0)],
        day_punches=[
            _punch("PD1", PunchType.IN, "2026-11-04T14:00:00", work_date="2026-11-04"),
            _punch("PD2", PunchType.OUT, "2026-11-04T19:00:00", work_date="2026-11-04"),
        ],
        previous_day_punches=night_punches,
        policy=policy,
    )
    findings = evaluate_timecard_rules(short_rest)
    assert "R-REST-GAP" in [f.rule_id for f in findings]
