"""Deterministic timestamp, overnight-shift, day-boundary, and punch-interval utilities."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.schemas.domain import PunchRecord, PunchType, ShiftRecord


def parse_iso(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1]
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt


def iso_week_dates(work_date_str: str) -> list[str]:
    """Return the 7 YYYY-MM-DD dates (Monday..Sunday) for the payroll week containing work_date."""
    anchor = date.fromisoformat(work_date_str)
    monday = anchor - timedelta(days=anchor.weekday())
    return [(monday + timedelta(days=offset)).isoformat() for offset in range(7)]


def resolve_work_date_for_punch(
    timestamp_str: str,
    punch_type: PunchType,
    candidate_shifts: list[ShiftRecord],
    recent_punches: list[PunchRecord],
) -> str:
    """Resolve logical shift work_date across overnight shifts and midnight day boundaries.

    1. If there is an unclosed IN punch from the previous calendar date (within 18h) and the incoming
       punch is OUT / BREAK_START / BREAK_END, bind to that open shift's work_date.
    2. Else match against any shift whose [scheduled_start - 3h, scheduled_end + 4h] window contains
       `timestamp_str` (picking the closest shift start/end). This binds both overnight OUT punches
       (e.g. 06:02 Tue -> Mon 22:00-06:00 shift) and early pre-midnight IN punches (e.g. 23:54 Sun ->
       Mon 00:00-08:00 shift).
    3. Fallback to calendar date of `timestamp_str`.
    """
    ts = parse_iso(timestamp_str)

    active_recent = [p for p in recent_punches if not p.is_superseded]
    active_recent.sort(key=lambda p: (parse_iso(p.timestamp), p.punch_id))

    if punch_type in {PunchType.OUT, PunchType.BREAK_START, PunchType.BREAK_END}:
        # Check if most recent work state is an open IN within 18 hours
        open_in_work_date: str | None = None
        open_in_dt: datetime | None = None
        for p in active_recent:
            p_dt = parse_iso(p.timestamp)
            if p_dt > ts:
                continue
            if p.punch_type == PunchType.IN:
                open_in_work_date = p.work_date
                open_in_dt = p_dt
            elif p.punch_type == PunchType.OUT:
                open_in_work_date = None
                open_in_dt = None
        if open_in_work_date and open_in_dt and timedelta(0) <= (ts - open_in_dt) <= timedelta(hours=18):
            return open_in_work_date

    best_shift: ShiftRecord | None = None
    best_distance_sec: float | None = None
    for shift in candidate_shifts:
        s_start = parse_iso(shift.scheduled_start)
        s_end = parse_iso(shift.scheduled_end)
        window_open = s_start - timedelta(hours=3)
        window_close = s_end + timedelta(hours=4)
        if window_open <= ts <= window_close:
            anchor_dt = s_start if punch_type == PunchType.IN else s_end
            dist = abs((ts - anchor_dt).total_seconds())
            if best_distance_sec is None or dist < best_distance_sec:
                best_distance_sec = dist
                best_shift = shift

    if best_shift is not None:
        return best_shift.work_date

    return ts.date().isoformat()


@dataclass(frozen=True)
class DayWorkSummary:
    active_punches: list[PunchRecord]
    gross_span_hours: float
    net_worked_hours: float
    break_minutes: float
    paired_intervals: list[tuple[datetime, datetime]]
    has_unclosed_in: bool
    open_in_punch: PunchRecord | None
    orphan_non_in_punch: PunchRecord | None
    has_unclosed_break: bool
    first_in: PunchRecord | None
    last_out: PunchRecord | None


def compute_day_work_summary(
    punches: list[PunchRecord],
    dup_punch_minutes: int = 3,
) -> DayWorkSummary:
    """Compute paired work intervals, unpaid breaks, and open/orphan punch states deterministically."""
    active = [p for p in punches if not p.is_superseded]
    active.sort(key=lambda p: (parse_iso(p.timestamp), p.punch_id))

    paired_intervals: list[tuple[datetime, datetime]] = []
    explicit_break_minutes = 0.0
    split_gap_break_minutes = 0.0

    current_in: PunchRecord | None = None
    current_break_start: PunchRecord | None = None
    orphan_non_in: PunchRecord | None = None
    unclosed_in: PunchRecord | None = None
    has_unclosed_break = False

    first_in: PunchRecord | None = None
    last_out: PunchRecord | None = None
    prev_out_dt: datetime | None = None

    for idx, p in enumerate(active):
        p_dt = parse_iso(p.timestamp)
        # Skip immediate duplicate tap of identical type within dup_punch_minutes when pairing intervals
        if idx > 0:
            prev_p = active[idx - 1]
            prev_dt = parse_iso(prev_p.timestamp)
            delta_min = (p_dt - prev_dt).total_seconds() / 60.0
            if p.punch_type == prev_p.punch_type and 0 <= delta_min <= dup_punch_minutes:
                continue

        if p.punch_type == PunchType.IN:
            if first_in is None:
                first_in = p
            if current_in is not None:
                # Previous IN was never closed before another distinct IN
                unclosed_in = current_in
            elif prev_out_dt is not None:
                gap_min = (p_dt - prev_out_dt).total_seconds() / 60.0
                if 5.0 <= gap_min <= 120.0:
                    split_gap_break_minutes += gap_min
            current_in = p
            current_break_start = None

        elif p.punch_type == PunchType.BREAK_START:
            if current_in is None:
                if orphan_non_in is None:
                    orphan_non_in = p
            else:
                current_break_start = p

        elif p.punch_type == PunchType.BREAK_END:
            if current_in is None:
                if orphan_non_in is None:
                    orphan_non_in = p
            elif current_break_start is not None:
                b_start_dt = parse_iso(current_break_start.timestamp)
                if p_dt > b_start_dt:
                    explicit_break_minutes += (p_dt - b_start_dt).total_seconds() / 60.0
                current_break_start = None
            else:
                if orphan_non_in is None:
                    orphan_non_in = p

        elif p.punch_type == PunchType.OUT:
            if current_in is None:
                if orphan_non_in is None:
                    orphan_non_in = p
            else:
                if current_break_start is not None:
                    has_unclosed_break = True
                    current_break_start = None
                in_dt = parse_iso(current_in.timestamp)
                if p_dt > in_dt:
                    paired_intervals.append((in_dt, p_dt))
                else:
                    if orphan_non_in is None:
                        orphan_non_in = p
                last_out = p
                prev_out_dt = p_dt
                current_in = None

    if current_in is not None and unclosed_in is None:
        unclosed_in = current_in
    if current_break_start is not None:
        has_unclosed_break = True

    gross_minutes = sum((end - start).total_seconds() / 60.0 for start, end in paired_intervals)
    total_break_minutes = explicit_break_minutes + split_gap_break_minutes
    net_minutes = max(0.0, gross_minutes - explicit_break_minutes)

    return DayWorkSummary(
        active_punches=active,
        gross_span_hours=round(gross_minutes / 60.0, 4),
        net_worked_hours=round(net_minutes / 60.0, 4),
        break_minutes=round(total_break_minutes, 2),
        paired_intervals=paired_intervals,
        has_unclosed_in=unclosed_in is not None or has_unclosed_break,
        open_in_punch=unclosed_in or current_break_start,
        orphan_non_in_punch=orphan_non_in,
        has_unclosed_break=has_unclosed_break,
        first_in=first_in,
        last_out=last_out,
    )


def compute_scheduled_net_hours(shifts: list[ShiftRecord]) -> float:
    total_min = 0.0
    for s in shifts:
        start = parse_iso(s.scheduled_start)
        end = parse_iso(s.scheduled_end)
        span_min = max(0.0, (end - start).total_seconds() / 60.0)
        net_min = max(0.0, span_min - s.scheduled_break_minutes)
        total_min += net_min
    return round(total_min / 60.0, 4)
