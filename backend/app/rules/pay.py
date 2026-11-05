"""Deterministic continuous pay-impact calculator (regular + daily/weekly overtime)."""

from __future__ import annotations

from dataclasses import dataclass

from app.config import PolicyDocument
from app.schemas.api import PayImpactPreview
from app.schemas.domain import PunchRecord, ShiftRecord

from .time_utils import (
    compute_day_work_summary,
    compute_scheduled_net_hours,
    iso_week_dates,
)


@dataclass(frozen=True)
class WeekPayBreakdown:
    regular_hours: float
    ot_hours: float
    day_net_hours: float
    day_ot_hours: float
    projected_weekly_hours: float


def compute_week_pay_breakdown(
    *,
    target_work_date: str,
    target_day_punches: list[PunchRecord],
    week_punches_by_date: dict[str, list[PunchRecord]],
    week_shifts_by_date: dict[str, list[ShiftRecord]],
    policy: PolicyDocument,
) -> WeekPayBreakdown:
    """Compute non-pyramiding daily + weekly regular and overtime hours across the payroll week."""
    dates = iso_week_dates(target_work_date)
    max_daily = policy.parameters.max_daily_hours
    weekly_threshold = policy.parameters.weekly_ot_threshold_hours
    dup_min = policy.parameters.dup_punch_minutes

    daily_regular_sum = 0.0
    daily_ot_sum = 0.0
    worked_sum = 0.0
    remaining_sched = 0.0
    target_day_net = 0.0
    target_day_ot = 0.0

    for d in dates:
        punches = (
            target_day_punches
            if d == target_work_date
            else week_punches_by_date.get(d, [])
        )
        if punches:
            summary = compute_day_work_summary(punches, dup_punch_minutes=dup_min)
            net = summary.net_worked_hours
            d_reg = min(net, max_daily)
            d_ot = max(0.0, net - max_daily)
            daily_regular_sum += d_reg
            daily_ot_sum += d_ot
            worked_sum += net
            if d == target_work_date:
                target_day_net = net
                target_day_ot = d_ot
        elif d > target_work_date:
            remaining_sched += compute_scheduled_net_hours(week_shifts_by_date.get(d, []))

    weekly_regular = min(daily_regular_sum, weekly_threshold)
    weekly_ot_from_reg = max(0.0, daily_regular_sum - weekly_threshold)
    total_ot = daily_ot_sum + weekly_ot_from_reg
    projected_weekly = worked_sum + remaining_sched

    return WeekPayBreakdown(
        regular_hours=round(weekly_regular, 2),
        ot_hours=round(total_ot, 2),
        day_net_hours=round(target_day_net, 2),
        day_ot_hours=round(target_day_ot, 2),
        projected_weekly_hours=round(projected_weekly, 2),
    )


def compute_pay_impact(
    *,
    hourly_rate: float,
    work_date: str,
    before_day_punches: list[PunchRecord],
    after_day_punches: list[PunchRecord],
    day_shifts: list[ShiftRecord],
    week_punches_by_date: dict[str, list[PunchRecord]],
    week_shifts_by_date: dict[str, list[ShiftRecord]],
    policy: PolicyDocument,
) -> PayImpactPreview:
    """Compute before/after regular & OT delta and determine whether a second approver is required."""
    before = compute_week_pay_breakdown(
        target_work_date=work_date,
        target_day_punches=before_day_punches,
        week_punches_by_date=week_punches_by_date,
        week_shifts_by_date=week_shifts_by_date,
        policy=policy,
    )
    after = compute_week_pay_breakdown(
        target_work_date=work_date,
        target_day_punches=after_day_punches,
        week_punches_by_date=week_punches_by_date,
        week_shifts_by_date=week_shifts_by_date,
        policy=policy,
    )

    reg_delta = round(after.regular_hours - before.regular_hours, 2)
    ot_delta = round(after.ot_hours - before.ot_hours, 2)
    total_delta = round(reg_delta + ot_delta, 2)
    sched_net = round(compute_scheduled_net_hours(day_shifts), 2)

    ot_mult = policy.parameters.ot_multiplier
    gross_delta = round(
        (reg_delta * hourly_rate) + (ot_delta * hourly_rate * ot_mult),
        2,
    )

    threshold = policy.parameters.high_impact_threshold_hours
    ot_threshold = policy.parameters.high_impact_ot_hours
    projected_weekly_ot = max(
        0.0, after.projected_weekly_hours - policy.parameters.weekly_ot_threshold_hours
    )

    reasons: list[str] = []
    if abs(total_delta) > threshold:
        reasons.append(f"|total hours delta| ({abs(total_delta):.2f}h) > {threshold:.1f}h threshold")
    if abs(ot_delta) >= ot_threshold:
        reasons.append(f"|overtime delta| ({abs(ot_delta):.2f}h) >= {ot_threshold:.1f}h OT gate")
    if after.day_ot_hours >= ot_threshold:
        reasons.append(f"daily overtime ({after.day_ot_hours:.2f}h) >= {ot_threshold:.1f}h OT gate")
    if projected_weekly_ot >= ot_threshold:
        reasons.append(
            f"projected weekly overtime ({projected_weekly_ot:.2f}h) >= {ot_threshold:.1f}h OT gate"
        )

    requires_second = len(reasons) > 0
    if requires_second:
        explanation = "Second approver required: " + "; ".join(reasons) + "."
    else:
        explanation = (
            f"Within single-approver threshold (delta {total_delta:+.2f}h <= {threshold:.1f}h, "
            f"OT delta {ot_delta:+.2f}h < {ot_threshold:.1f}h)."
        )

    return PayImpactPreview(
        hourly_rate=hourly_rate,
        regular_hours_before=before.regular_hours,
        ot_hours_before=before.ot_hours,
        regular_hours_after=after.regular_hours,
        ot_hours_after=after.ot_hours,
        regular_hours_delta=reg_delta,
        ot_hours_delta=ot_delta,
        total_hours_delta=total_delta,
        scheduled_net_hours=sched_net,
        projected_weekly_hours_after=after.projected_weekly_hours,
        estimated_gross_pay_delta=gross_delta,
        high_impact_threshold_hours=threshold,
        requires_second_approver=requires_second,
        explanation=explanation,
    )
