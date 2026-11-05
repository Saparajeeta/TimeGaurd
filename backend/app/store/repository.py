"""Deterministic Timecard, Exception, Proposal, and Telemetry Repository."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import date, timedelta
from typing import Any, Optional

from app.audit.ledger import append_audit_event, verify_audit_chain
from app.config import PolicyDocument
from app.llm.client import LLMClient
from app.observability import compute_percentile, logger, utc_now_iso
from app.rules.engine import RuleFinding, TimecardEvaluationInput, evaluate_timecard_rules
from app.rules.time_utils import (
    compute_day_work_summary,
    compute_scheduled_net_hours,
    iso_week_dates,
    resolve_work_date_for_punch,
)
from app.schemas.api import (
    ApprovalRecordView,
    BulkDecisionItemResult,
    BulkDecisionResponse,
    DecisionResponse,
    ExceptionDetailResponse,
    ExceptionSummary,
    MetricsResponse,
    PayImpactPreview,
    PunchCreateRequest,
    PunchIngestResponse,
    StoredProposalView,
    TriggeredRuleDetail,
    ValidatorCheckItem,
)
from app.schemas.domain import (
    SEVERITY_RANK,
    ActionType,
    BadgeType,
    DecisionType,
    EmployeeRecord,
    ExceptionStatus,
    ProposalSource,
    PunchRecord,
    Role,
    Severity,
    ShiftRecord,
)
from app.schemas.proposal import (
    AddMissingPunchParams,
    AdjustPunchParams,
    InsertBreakParams,
    Proposal,
)
from app.validator.checks import validate_proposal_full
from app.validator.harness import run_governed_proposer

from .database import Database


def _default_payroll_cutoff(work_date_str: str) -> str:
    """Compute upcoming Friday 17:00 payroll cutoff for the payroll week containing work_date."""
    d = date.fromisoformat(work_date_str)
    monday = d - timedelta(days=d.weekday())
    friday = monday + timedelta(days=4)
    if friday < d:
        friday = monday + timedelta(days=6)
    return f"{friday.isoformat()}T17:00:00"


class TimeGuardRepository:
    def __init__(self, db: Database, policy: PolicyDocument) -> None:
        self.db = db
        self.policy = policy

    # ------------------------ Employees & Shifts ------------------------

    def list_employees(self) -> list[EmployeeRecord]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT employee_id, full_name, department, role_title, hourly_rate "
                "FROM employees ORDER BY employee_id"
            ).fetchall()
        return [EmployeeRecord(**dict(r)) for r in rows]

    def _get_employee(self, conn: sqlite3.Connection, employee_id: str) -> EmployeeRecord:
        row = conn.execute(
            "SELECT employee_id, full_name, department, role_title, hourly_rate "
            "FROM employees WHERE employee_id = ?",
            (employee_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown employee_id '{employee_id}'")
        return EmployeeRecord(**dict(row))

    def _get_all_employee_names(self, conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute("SELECT full_name FROM employees").fetchall()
        return [str(r["full_name"]) for r in rows]

    def _get_shifts_for_dates(
        self, conn: sqlite3.Connection, employee_id: str, dates: list[str]
    ) -> dict[str, list[ShiftRecord]]:
        if not dates:
            return {}
        placeholders = ",".join("?" for _ in dates)
        rows = conn.execute(
            f"SELECT shift_id, employee_id, work_date, scheduled_start, scheduled_end, scheduled_break_minutes "
            f"FROM shifts WHERE employee_id = ? AND work_date IN ({placeholders}) ORDER BY scheduled_start",
            [employee_id, *dates],
        ).fetchall()
        grouped: dict[str, list[ShiftRecord]] = {d: [] for d in dates}
        for r in rows:
            rec = ShiftRecord(**dict(r))
            grouped.setdefault(rec.work_date, []).append(rec)
        return grouped

    def _get_punches_for_dates(
        self, conn: sqlite3.Connection, employee_id: str, dates: list[str]
    ) -> dict[str, list[PunchRecord]]:
        if not dates:
            return {}
        placeholders = ",".join("?" for _ in dates)
        rows = conn.execute(
            f"SELECT punch_id, employee_id, work_date, punch_type, timestamp, note, source, is_superseded "
            f"FROM punches WHERE employee_id = ? AND work_date IN ({placeholders}) ORDER BY timestamp, punch_id",
            [employee_id, *dates],
        ).fetchall()
        grouped: dict[str, list[PunchRecord]] = {d: [] for d in dates}
        for r in rows:
            data = dict(r)
            data["is_superseded"] = bool(data["is_superseded"])
            rec = PunchRecord(**data)
            grouped.setdefault(rec.work_date, []).append(rec)
        return grouped

    def _build_eval_input(
        self, conn: sqlite3.Connection, employee_id: str, work_date: str
    ) -> TimecardEvaluationInput:
        anchor = date.fromisoformat(work_date)
        prev_date = (anchor - timedelta(days=1)).isoformat()
        next_date = (anchor + timedelta(days=1)).isoformat()
        week_dates = iso_week_dates(work_date)
        query_dates = sorted(set([prev_date, work_date, next_date, *week_dates]))

        shifts_by_date = self._get_shifts_for_dates(conn, employee_id, query_dates)
        punches_by_date = self._get_punches_for_dates(conn, employee_id, query_dates)

        adjacent_shifts = shifts_by_date.get(prev_date, []) + shifts_by_date.get(next_date, [])
        week_shifts = {d: shifts_by_date.get(d, []) for d in week_dates}
        week_punches = {d: punches_by_date.get(d, []) for d in week_dates}

        return TimecardEvaluationInput(
            employee_id=employee_id,
            work_date=work_date,
            day_punches=punches_by_date.get(work_date, []),
            day_shifts=shifts_by_date.get(work_date, []),
            policy=self.policy,
            adjacent_shifts=adjacent_shifts,
            previous_day_punches=punches_by_date.get(prev_date, []),
            week_punches_by_date=week_punches,
            week_shifts_by_date=week_shifts,
            as_of=None,
        )

    # ------------------------ Punch Ingestion & Rule Sync ------------------------

    def ingest_punch(
        self,
        req: PunchCreateRequest,
        *,
        actor_id: str,
        trace_id: str,
    ) -> PunchIngestResponse:
        with self.db.connect() as conn:
            self._get_employee(conn, req.employee_id)
            ts_date = req.timestamp[:10]
            d_obj = date.fromisoformat(ts_date)
            nearby_dates = [
                (d_obj - timedelta(days=1)).isoformat(),
                ts_date,
                (d_obj + timedelta(days=1)).isoformat(),
            ]
            cand_shifts_map = self._get_shifts_for_dates(conn, req.employee_id, nearby_dates)
            cand_shifts = [s for lst in cand_shifts_map.values() for s in lst]
            recent_punches_map = self._get_punches_for_dates(conn, req.employee_id, nearby_dates)
            recent_punches = [p for lst in recent_punches_map.values() for p in lst]

            resolved_work_date = req.work_date or resolve_work_date_for_punch(
                req.timestamp, req.punch_type, cand_shifts, recent_punches
            )

            punch_id = f"P-{uuid.uuid4().hex[:8].upper()}"
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO punches (punch_id, employee_id, work_date, punch_type, timestamp, note, source, is_superseded, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'CLOCK_TERMINAL', 0, ?)
                """,
                (
                    punch_id,
                    req.employee_id,
                    resolved_work_date,
                    req.punch_type.value,
                    req.timestamp,
                    req.note,
                    now,
                ),
            )

            punch_record = PunchRecord(
                punch_id=punch_id,
                employee_id=req.employee_id,
                work_date=resolved_work_date,
                punch_type=req.punch_type,
                timestamp=req.timestamp,
                note=req.note,
                source="CLOCK_TERMINAL",
                is_superseded=False,
            )

            append_audit_event(
                conn,
                trace_id=trace_id,
                actor=actor_id,
                event_type="PUNCH_INGESTED",
                payload={
                    "punch_id": punch_id,
                    "employee_id": req.employee_id,
                    "work_date": resolved_work_date,
                    "punch_type": req.punch_type.value,
                    "timestamp": req.timestamp,
                    "note": req.note,
                },
            )

            detected, resolved_ids = self._sync_exceptions_for_day(
                conn,
                employee_id=req.employee_id,
                work_date=resolved_work_date,
                actor_id="RULES_ENGINE",
                trace_id=trace_id,
            )

            logger.info(
                "punch_ingested",
                trace_id,
                punch_id=punch_id,
                employee_id=req.employee_id,
                work_date=resolved_work_date,
                detected_count=len(detected),
                note=req.note,
            )

            return PunchIngestResponse(
                punch=punch_record,
                detected_exceptions=detected,
                resolved_exception_ids=resolved_ids,
                trace_id=trace_id,
            )

    def _sync_exceptions_for_day(
        self,
        conn: sqlite3.Connection,
        *,
        employee_id: str,
        work_date: str,
        actor_id: str,
        trace_id: str,
    ) -> tuple[list[ExceptionSummary], list[str]]:
        eval_input = self._build_eval_input(conn, employee_id, work_date)
        findings = evaluate_timecard_rules(eval_input)
        findings_by_rule: dict[str, RuleFinding] = {f.rule_id: f for f in findings}

        existing_rows = conn.execute(
            "SELECT * FROM exceptions WHERE employee_id = ? AND work_date = ?",
            (employee_id, work_date),
        ).fetchall()
        existing_by_rule = {str(r["rule_id"]): r for r in existing_rows}

        now = utc_now_iso()
        cutoff = _default_payroll_cutoff(work_date)
        resolved_ids: list[str] = []

        # 1. Upsert currently active findings
        for rule_id, finding in findings_by_rule.items():
            if rule_id in existing_by_rule:
                row = existing_by_rule[rule_id]
                exc_id = str(row["exception_id"])
                new_status = (
                    ExceptionStatus.OPEN.value
                    if row["status"] in {ExceptionStatus.RESOLVED.value, ExceptionStatus.REJECTED.value}
                    else str(row["status"])
                )
                conn.execute(
                    """
                    UPDATE exceptions
                    SET severity = ?, evidence_punch_ids_json = ?, evidence_summary = ?,
                        details_json = ?, status = ?, updated_at = ?
                    WHERE exception_id = ?
                    """,
                    (
                        finding.severity.value,
                        json.dumps(finding.evidence_punch_ids),
                        finding.evidence_summary,
                        json.dumps(finding.details),
                        new_status,
                        now,
                        exc_id,
                    ),
                )
            else:
                exc_id = f"EXC-{uuid.uuid4().hex[:8].upper()}"
                conn.execute(
                    """
                    INSERT INTO exceptions (
                        exception_id, employee_id, work_date, rule_id, rule_name, severity,
                        status, payroll_cutoff_at, evidence_punch_ids_json, evidence_summary,
                        details_json, requires_second_approver, first_approved_by, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, 0, NULL, ?, ?)
                    """,
                    (
                        exc_id,
                        employee_id,
                        work_date,
                        finding.rule_id,
                        finding.rule_name,
                        finding.severity.value,
                        cutoff,
                        json.dumps(finding.evidence_punch_ids),
                        finding.evidence_summary,
                        json.dumps(finding.details),
                        now,
                        now,
                    ),
                )
                append_audit_event(
                    conn,
                    trace_id=trace_id,
                    actor=actor_id,
                    event_type="EXCEPTION_DETECTED",
                    payload={
                        "exception_id": exc_id,
                        "employee_id": employee_id,
                        "work_date": work_date,
                        "rule_id": finding.rule_id,
                        "severity": finding.severity.value,
                        "evidence_punch_ids": finding.evidence_punch_ids,
                    },
                )

        # 2. Mark previously active exceptions resolved if no longer triggered
        for rule_id, row in existing_by_rule.items():
            if rule_id not in findings_by_rule and row["status"] not in {
                ExceptionStatus.RESOLVED.value,
            }:
                exc_id = str(row["exception_id"])
                conn.execute(
                    "UPDATE exceptions SET status = 'RESOLVED', updated_at = ? WHERE exception_id = ?",
                    (now, exc_id),
                )
                resolved_ids.append(exc_id)

        active_summaries = [
            self._row_to_exception_summary(conn, r)
            for r in conn.execute(
                "SELECT * FROM exceptions WHERE employee_id = ? AND work_date = ? AND status != 'RESOLVED'",
                (employee_id, work_date),
            ).fetchall()
        ]
        active_summaries.sort(
            key=lambda s: (SEVERITY_RANK[s.severity.value], s.payroll_cutoff_at, s.exception_id)
        )
        return active_summaries, resolved_ids

    # ------------------------ Exception Queries ------------------------

    def _get_current_proposal_row(
        self, conn: sqlite3.Connection, exception_id: str
    ) -> Optional[sqlite3.Row]:
        return conn.execute(
            "SELECT * FROM proposals WHERE exception_id = ? AND is_current = 1 ORDER BY created_at DESC LIMIT 1",
            (exception_id,),
        ).fetchone()

    def _row_to_stored_proposal_view(self, prop_row: sqlite3.Row) -> StoredProposalView:
        proposal = Proposal.model_validate(json.loads(prop_row["proposal_json"]))
        checks = [
            ValidatorCheckItem.model_validate(c)
            for c in json.loads(prop_row["validator_checks_json"])
        ]
        pay_impact = PayImpactPreview.model_validate(json.loads(prop_row["pay_impact_json"]))
        return StoredProposalView(
            proposal_id=str(prop_row["proposal_id"]),
            proposal=proposal,
            source=ProposalSource(prop_row["source"]),
            model_name=str(prop_row["model_name"]),
            attempts=int(prop_row["attempts"]),
            retry_errors=json.loads(prop_row["retry_errors_json"]),
            latency_ms=float(prop_row["latency_ms"]),
            prompt_tokens=prop_row["prompt_tokens"],
            completion_tokens=prop_row["completion_tokens"],
            validator_checks=checks,
            all_blocking_passed=bool(prop_row["all_blocking_passed"]),
            requires_second_approver=bool(prop_row["requires_second_approver"]),
            warning_banner=prop_row["warning_banner"],
            pay_impact=pay_impact,
            created_at=str(prop_row["created_at"]),
        )

    def _row_to_exception_summary(
        self, conn: sqlite3.Connection, row: sqlite3.Row
    ) -> ExceptionSummary:
        emp = self._get_employee(conn, str(row["employee_id"]))
        prop_row = self._get_current_proposal_row(conn, str(row["exception_id"]))

        badges: list[BadgeType] = []
        proposal_action: Optional[str] = None
        proposal_confidence: Optional[float] = None
        pay_delta: Optional[float] = None
        eligible_bulk = False
        req_second = bool(row["requires_second_approver"])

        if prop_row is not None:
            prop_view = self._row_to_stored_proposal_view(prop_row)
            proposal_action = prop_view.proposal.action.value
            proposal_confidence = prop_view.proposal.confidence
            pay_delta = prop_view.pay_impact.total_hours_delta
            req_second = req_second or prop_view.requires_second_approver

            if prop_view.source == ProposalSource.AI:
                badges.append(BadgeType.AI)
            else:
                badges.append(BadgeType.FALLBACK)

            if prop_view.warning_banner or row["status"] == ExceptionStatus.ESCALATED.value:
                badges.append(BadgeType.ESCALATED)

            if req_second:
                badges.append(BadgeType.NEEDS_2ND_APPROVAL)

            # Bulk approve eligibility: human action over low-impact, validator-clean (V1-V8 all passed)
            v1_to_v8_clean = all(c.passed for c in prop_view.validator_checks)
            eligible_bulk = (
                row["status"] == ExceptionStatus.PROPOSED.value
                and prop_view.all_blocking_passed
                and v1_to_v8_clean
                and not req_second
                and prop_view.warning_banner is None
            )
        else:
            if row["status"] == ExceptionStatus.ESCALATED.value:
                badges.append(BadgeType.ESCALATED)
            if req_second:
                badges.append(BadgeType.NEEDS_2ND_APPROVAL)

        return ExceptionSummary(
            exception_id=str(row["exception_id"]),
            employee_id=emp.employee_id,
            employee_name=emp.full_name,
            department=emp.department,
            work_date=str(row["work_date"]),
            rule_id=str(row["rule_id"]),
            rule_name=str(row["rule_name"]),
            severity=Severity(row["severity"]),
            status=ExceptionStatus(row["status"]),
            payroll_cutoff_at=str(row["payroll_cutoff_at"]),
            evidence_summary=str(row["evidence_summary"]),
            evidence_punch_ids=json.loads(row["evidence_punch_ids_json"]),
            badges=badges,
            requires_second_approver=req_second,
            first_approved_by=row["first_approved_by"],
            eligible_for_bulk_approve=eligible_bulk,
            proposal_action=proposal_action,
            proposal_confidence=proposal_confidence,
            pay_hours_delta=pay_delta,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def list_exceptions(
        self,
        *,
        status: Optional[str] = None,
        severity: Optional[str] = None,
    ) -> list[ExceptionSummary]:
        with self.db.connect() as conn:
            clauses: list[str] = []
            params: list[Any] = []
            if status:
                clauses.append("status = ?")
                params.append(status)
            if severity:
                clauses.append("severity = ?")
                params.append(severity)
            where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = conn.execute(f"SELECT * FROM exceptions {where_sql}", params).fetchall()
            items = [self._row_to_exception_summary(conn, r) for r in rows]

        # Sort strictly by severity (CRITICAL..LOW) then payroll_cutoff_at ascending
        items.sort(
            key=lambda x: (
                0 if x.status != ExceptionStatus.RESOLVED else 1,
                SEVERITY_RANK[x.severity.value],
                x.payroll_cutoff_at,
                x.exception_id,
            )
        )
        return items

    def get_exception_detail(
        self, exception_id: str, *, trace_id: str
    ) -> ExceptionDetailResponse:
        with self.db.connect() as conn:
            return self._build_exception_detail(conn, exception_id, trace_id=trace_id)

    def _build_exception_detail(
        self, conn: sqlite3.Connection, exception_id: str, *, trace_id: str
    ) -> ExceptionDetailResponse:
        row = conn.execute(
            "SELECT * FROM exceptions WHERE exception_id = ?", (exception_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Exception '{exception_id}' not found")

        summary = self._row_to_exception_summary(conn, row)
        emp = self._get_employee(conn, summary.employee_id)
        eval_input = self._build_eval_input(conn, summary.employee_id, summary.work_date)
        findings = evaluate_timecard_rules(eval_input)
        co_triggered = [
            TriggeredRuleDetail(
                rule_id=f.rule_id,
                rule_name=f.rule_name,
                severity=f.severity,
                description=f.description,
                evidence_punch_ids=f.evidence_punch_ids,
                evidence_summary=f.evidence_summary,
                details=f.details,
            )
            for f in findings
        ]

        # Week worked & remaining scheduled hours
        week_dates = iso_week_dates(summary.work_date)
        worked_to_date = 0.0
        rem_sched = 0.0
        for d in week_dates:
            p_list = eval_input.week_punches_by_date.get(d, [])
            if p_list:
                worked_to_date += compute_day_work_summary(
                    p_list, self.policy.parameters.dup_punch_minutes
                ).net_worked_hours
            elif d > summary.work_date:
                rem_sched += compute_scheduled_net_hours(
                    eval_input.week_shifts_by_date.get(d, [])
                )

        prop_row = self._get_current_proposal_row(conn, exception_id)
        current_prop = self._row_to_stored_proposal_view(prop_row) if prop_row else None

        approval_rows = conn.execute(
            "SELECT approval_id, exception_id, actor_id, actor_role, decision, approval_step, comment, created_at "
            "FROM approvals WHERE exception_id = ? ORDER BY created_at ASC",
            (exception_id,),
        ).fetchall()
        approvals = [
            ApprovalRecordView(
                approval_id=str(ar["approval_id"]),
                exception_id=str(ar["exception_id"]),
                actor_id=str(ar["actor_id"]),
                actor_role=str(ar["actor_role"]),
                decision=DecisionType(ar["decision"]),
                approval_step=int(ar["approval_step"]),
                comment=str(ar["comment"]),
                created_at=str(ar["created_at"]),
            )
            for ar in approval_rows
        ]

        return ExceptionDetailResponse(
            exception=summary,
            employee=emp,
            day_shifts=eval_input.day_shifts,
            day_punches=eval_input.day_punches,
            co_triggered_rules=co_triggered,
            week_worked_hours_to_date=round(worked_to_date, 2),
            week_remaining_scheduled_hours=round(rem_sched, 2),
            current_proposal=current_prop,
            approvals=approvals,
            trace_id=trace_id,
        )

    # ------------------------ Governed Proposal Generation ------------------------

    def generate_proposal_for_exception(
        self,
        exception_id: str,
        *,
        llm_client: LLMClient,
        actor_id: str,
        trace_id: str,
        force_regenerate: bool = False,
    ) -> ExceptionDetailResponse:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM exceptions WHERE exception_id = ?", (exception_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Exception '{exception_id}' not found")

            if row["status"] == ExceptionStatus.RESOLVED.value:
                raise ValueError(f"Exception '{exception_id}' is already RESOLVED")

            existing_prop = self._get_current_proposal_row(conn, exception_id)
            if existing_prop is not None and not force_regenerate:
                return self._build_exception_detail(conn, exception_id, trace_id=trace_id)

            employee_id = str(row["employee_id"])
            work_date = str(row["work_date"])
            target_rule_id = str(row["rule_id"])
            emp = self._get_employee(conn, employee_id)
            forbidden_names = self._get_all_employee_names(conn)

            eval_input = self._build_eval_input(conn, employee_id, work_date)
            findings = evaluate_timecard_rules(eval_input)
            triggered_ids = sorted({target_rule_id, *(f.rule_id for f in findings)})

            all_punches_rows = conn.execute(
                "SELECT punch_id, employee_id, work_date, punch_type, timestamp, note, source, is_superseded FROM punches"
            ).fetchall()
            all_punches = [
                PunchRecord(**{**dict(pr), "is_superseded": bool(pr["is_superseded"])})
                for pr in all_punches_rows
            ]

            outcome = run_governed_proposer(
                llm_client=llm_client,
                exception_id=exception_id,
                target_rule_id=target_rule_id,
                triggered_rule_ids=triggered_ids,
                evidence_summary=str(row["evidence_summary"]),
                eval_input=eval_input,
                all_known_punches=all_punches,
                hourly_rate=emp.hourly_rate,
                forbidden_names=forbidden_names,
            )

            now = utc_now_iso()
            # Persist failed attempt telemetry for /metrics observability
            for failure in outcome.attempt_failures:
                for fcode in failure.failure_codes:
                    conn.execute(
                        """
                        INSERT INTO validator_telemetry (ts, trace_id, exception_id, attempt_number, failure_code, details)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (now, trace_id, exception_id, failure.attempt_number, fcode, failure.details),
                    )
                append_audit_event(
                    conn,
                    trace_id=trace_id,
                    actor="VALIDATOR_HARNESS",
                    event_type="PROPOSAL_ATTEMPT_REJECTED",
                    payload={
                        "exception_id": exception_id,
                        "attempt_number": failure.attempt_number,
                        "failure_codes": failure.failure_codes,
                        "details": failure.details,
                    },
                )

            # Record non-blocking V7/V8 routing flags in telemetry as well for observability
            for chk in outcome.bundle.checks:
                if not chk.blocking and not chk.passed and chk.failure_code:
                    conn.execute(
                        """
                        INSERT INTO validator_telemetry (ts, trace_id, exception_id, attempt_number, failure_code, details)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (now, trace_id, exception_id, outcome.attempts, chk.failure_code, chk.details),
                    )

            assert outcome.bundle.proposal is not None
            assert outcome.bundle.pay_impact is not None

            conn.execute(
                "UPDATE proposals SET is_current = 0 WHERE exception_id = ?",
                (exception_id,),
            )
            proposal_id = f"PROP-{uuid.uuid4().hex[:8].upper()}"
            conn.execute(
                """
                INSERT INTO proposals (
                    proposal_id, exception_id, proposal_json, source, model_name, attempts,
                    retry_errors_json, latency_ms, prompt_tokens, completion_tokens,
                    validator_checks_json, all_blocking_passed, requires_second_approver,
                    warning_banner, pay_impact_json, is_current, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    proposal_id,
                    exception_id,
                    outcome.bundle.proposal.model_dump_json(),
                    outcome.source.value,
                    outcome.model_name,
                    outcome.attempts,
                    json.dumps(outcome.retry_errors),
                    outcome.total_latency_ms,
                    outcome.prompt_tokens,
                    outcome.completion_tokens,
                    json.dumps([c.model_dump() for c in outcome.bundle.checks]),
                    1 if outcome.bundle.all_blocking_passed else 0,
                    1 if outcome.bundle.requires_second_approver else 0,
                    outcome.bundle.warning_banner,
                    outcome.bundle.pay_impact.model_dump_json(),
                    now,
                ),
            )

            next_status = (
                ExceptionStatus.ESCALATED.value
                if (
                    outcome.source == ProposalSource.FALLBACK
                    and outcome.bundle.proposal.action == ActionType.FLAG_FOR_MANAGER
                )
                else ExceptionStatus.PROPOSED.value
            )
            conn.execute(
                """
                UPDATE exceptions
                SET status = ?, requires_second_approver = ?, first_approved_by = NULL, updated_at = ?
                WHERE exception_id = ?
                """,
                (
                    next_status,
                    1 if outcome.bundle.requires_second_approver else 0,
                    now,
                    exception_id,
                ),
            )

            append_audit_event(
                conn,
                trace_id=trace_id,
                actor=actor_id,
                event_type=(
                    "PROPOSAL_FALLBACK_GENERATED"
                    if outcome.source == ProposalSource.FALLBACK
                    else "PROPOSAL_GENERATED"
                ),
                payload={
                    "proposal_id": proposal_id,
                    "exception_id": exception_id,
                    "employee_id": employee_id,
                    "action": outcome.bundle.proposal.action.value,
                    "source": outcome.source.value,
                    "model_name": outcome.model_name,
                    "attempts": outcome.attempts,
                    "confidence": outcome.bundle.proposal.confidence,
                    "needs_human": outcome.bundle.proposal.needs_human,
                    "requires_second_approver": outcome.bundle.requires_second_approver,
                    "pay_hours_delta": outcome.bundle.pay_impact.total_hours_delta,
                },
            )

            logger.info(
                "proposal_generated",
                trace_id,
                exception_id=exception_id,
                proposal_id=proposal_id,
                source=outcome.source.value,
                attempts=outcome.attempts,
                latency_ms=outcome.total_latency_ms,
            )

            return self._build_exception_detail(conn, exception_id, trace_id=trace_id)

    # ------------------------ Human Approval Gate ------------------------

    def record_decision(
        self,
        exception_id: str,
        *,
        decision: DecisionType,
        actor_id: str,
        actor_role: Role,
        comment: str,
        edited_proposal: Optional[Proposal],
        trace_id: str,
    ) -> DecisionResponse:
        with self.db.connect() as conn:
            if actor_role == Role.EMPLOYEE:
                append_audit_event(
                    conn,
                    trace_id=trace_id,
                    actor=actor_id,
                    event_type="AUTHZ_DENIED",
                    payload={
                        "exception_id": exception_id,
                        "actor_role": actor_role.value,
                        "attempted_decision": decision.value,
                    },
                )
                raise PermissionError("Employees cannot approve, edit, or reject timecard exceptions.")

            row = conn.execute(
                "SELECT * FROM exceptions WHERE exception_id = ?", (exception_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Exception '{exception_id}' not found")

            current_status = ExceptionStatus(row["status"])
            if current_status == ExceptionStatus.RESOLVED:
                raise ValueError(f"Exception '{exception_id}' is already RESOLVED.")

            prop_row = self._get_current_proposal_row(conn, exception_id)
            if prop_row is None and decision != DecisionType.EDIT:
                raise ValueError(
                    "Cannot approve or reject before a verified proposal exists; call /propose first."
                )

            now = utc_now_iso()
            employee_id = str(row["employee_id"])
            work_date = str(row["work_date"])
            target_rule_id = str(row["rule_id"])

            # Handle REJECT immediately without mutating timecard
            if decision == DecisionType.REJECT:
                approval_id = f"APP-{uuid.uuid4().hex[:8].upper()}"
                conn.execute(
                    """
                    INSERT INTO approvals (approval_id, exception_id, proposal_id, actor_id, actor_role, decision, approval_step, comment, created_at)
                    VALUES (?, ?, ?, ?, ?, 'REJECT', 1, ?, ?)
                    """,
                    (
                        approval_id,
                        exception_id,
                        prop_row["proposal_id"] if prop_row else None,
                        actor_id,
                        actor_role.value,
                        comment,
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE exceptions SET status = 'REJECTED', first_approved_by = NULL, updated_at = ? WHERE exception_id = ?",
                    (now, exception_id),
                )
                append_audit_event(
                    conn,
                    trace_id=trace_id,
                    actor=actor_id,
                    event_type="DECISION_REJECTED",
                    payload={
                        "approval_id": approval_id,
                        "exception_id": exception_id,
                        "actor_role": actor_role.value,
                        "comment": comment,
                    },
                )
                detail = self._build_exception_detail(conn, exception_id, trace_id=trace_id)
                return DecisionResponse(
                    exception=detail.exception,
                    applied_to_timecard=False,
                    status_message="Proposal rejected; timecard was not modified.",
                    approvals=detail.approvals,
                    trace_id=trace_id,
                )

            # If decision == EDIT, re-validate edited_proposal through V1-V8 before accepting
            if decision == DecisionType.EDIT:
                if edited_proposal is None:
                    raise ValueError("edited_proposal is required when decision == EDIT")

                emp = self._get_employee(conn, employee_id)
                eval_input = self._build_eval_input(conn, employee_id, work_date)
                findings = evaluate_timecard_rules(eval_input)
                triggered_ids = sorted({target_rule_id, *(f.rule_id for f in findings)})
                all_punches_rows = conn.execute(
                    "SELECT punch_id, employee_id, work_date, punch_type, timestamp, note, source, is_superseded FROM punches"
                ).fetchall()
                all_punches = [
                    PunchRecord(**{**dict(pr), "is_superseded": bool(pr["is_superseded"])})
                    for pr in all_punches_rows
                ]
                edit_bundle = validate_proposal_full(
                    edited_proposal,
                    expected_exception_id=exception_id,
                    target_rule_id=target_rule_id,
                    triggered_rule_ids=triggered_ids,
                    eval_input=eval_input,
                    all_known_punches=all_punches,
                    hourly_rate=emp.hourly_rate,
                )
                if not edit_bundle.all_blocking_passed:
                    raise ValueError(
                        "Edited proposal failed validator checks: "
                        + "; ".join(edit_bundle.blocking_errors)
                    )
                assert edit_bundle.proposal is not None
                assert edit_bundle.pay_impact is not None

                conn.execute(
                    "UPDATE proposals SET is_current = 0 WHERE exception_id = ?",
                    (exception_id,),
                )
                new_prop_id = f"PROP-{uuid.uuid4().hex[:8].upper()}"
                conn.execute(
                    """
                    INSERT INTO proposals (
                        proposal_id, exception_id, proposal_json, source, model_name, attempts,
                        retry_errors_json, latency_ms, prompt_tokens, completion_tokens,
                        validator_checks_json, all_blocking_passed, requires_second_approver,
                        warning_banner, pay_impact_json, is_current, created_at
                    ) VALUES (?, ?, ?, 'FALLBACK', ?, 1, '[]', 0.0, NULL, NULL, ?, 1, ?, ?, ?, 1, ?)
                    """,
                    (
                        new_prop_id,
                        exception_id,
                        edit_bundle.proposal.model_dump_json(),
                        f"manager-edited({actor_id})",
                        json.dumps([c.model_dump() for c in edit_bundle.checks]),
                        1 if edit_bundle.requires_second_approver else 0,
                        edit_bundle.warning_banner,
                        edit_bundle.pay_impact.model_dump_json(),
                        now,
                    ),
                )
                prop_row = self._get_current_proposal_row(conn, exception_id)
                current_status = ExceptionStatus.PROPOSED
                conn.execute(
                    "UPDATE exceptions SET status = 'PROPOSED', first_approved_by = NULL, requires_second_approver = ?, updated_at = ? WHERE exception_id = ?",
                    (1 if edit_bundle.requires_second_approver else 0, now, exception_id),
                )

            assert prop_row is not None
            prop_view = self._row_to_stored_proposal_view(prop_row)
            if not prop_view.all_blocking_passed:
                raise ValueError("Proposal has blocking validator errors and cannot be approved.")

            needs_second = bool(row["requires_second_approver"]) or prop_view.requires_second_approver

            # Step 1 of two-person approval
            if needs_second and current_status != ExceptionStatus.PENDING_SECOND_APPROVAL:
                approval_id = f"APP-{uuid.uuid4().hex[:8].upper()}"
                conn.execute(
                    """
                    INSERT INTO approvals (approval_id, exception_id, proposal_id, actor_id, actor_role, decision, approval_step, comment, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        approval_id,
                        exception_id,
                        prop_view.proposal_id,
                        actor_id,
                        actor_role.value,
                        decision.value,
                        comment,
                        now,
                    ),
                )
                conn.execute(
                    """
                    UPDATE exceptions
                    SET status = 'PENDING_SECOND_APPROVAL', requires_second_approver = 1,
                        first_approved_by = ?, updated_at = ?
                    WHERE exception_id = ?
                    """,
                    (actor_id, now, exception_id),
                )
                append_audit_event(
                    conn,
                    trace_id=trace_id,
                    actor=actor_id,
                    event_type="FIRST_APPROVAL_RECORDED",
                    payload={
                        "approval_id": approval_id,
                        "exception_id": exception_id,
                        "proposal_id": prop_view.proposal_id,
                        "actor_role": actor_role.value,
                        "pay_hours_delta": prop_view.pay_impact.total_hours_delta,
                        "awaiting_second_approver": True,
                    },
                )
                detail = self._build_exception_detail(conn, exception_id, trace_id=trace_id)
                return DecisionResponse(
                    exception=detail.exception,
                    applied_to_timecard=False,
                    status_message=(
                        f"Primary approval recorded by {actor_id}. High pay-impact threshold exceeded — "
                        "awaiting second approval from a different manager or payroll_admin."
                    ),
                    approvals=detail.approvals,
                    trace_id=trace_id,
                )

            # Step 2 of two-person approval: enforce distinct human approvers
            approval_step = 1
            if current_status == ExceptionStatus.PENDING_SECOND_APPROVAL:
                first_actor = str(row["first_approved_by"] or "")
                if first_actor == actor_id:
                    append_audit_event(
                        conn,
                        trace_id=trace_id,
                        actor=actor_id,
                        event_type="SECOND_APPROVAL_CONFLICT",
                        payload={
                            "exception_id": exception_id,
                            "first_approved_by": first_actor,
                            "attempted_second_approver": actor_id,
                        },
                    )
                    raise LookupError(
                        f"Two-person integrity violation: second approver must differ from first approver ({first_actor})."
                    )
                approval_step = 2

            # Apply approved proposal to SQLite timecard store
            applied_mutation = self._apply_proposal_to_store(
                conn,
                proposal=prop_view.proposal,
                employee_id=employee_id,
                work_date=work_date,
                now=now,
            )

            approval_id = f"APP-{uuid.uuid4().hex[:8].upper()}"
            conn.execute(
                """
                INSERT INTO approvals (approval_id, exception_id, proposal_id, actor_id, actor_role, decision, approval_step, comment, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    exception_id,
                    prop_view.proposal_id,
                    actor_id,
                    actor_role.value,
                    decision.value,
                    approval_step,
                    comment,
                    now,
                ),
            )
            conn.execute(
                "UPDATE exceptions SET status = 'RESOLVED', updated_at = ? WHERE exception_id = ?",
                (now, exception_id),
            )

            append_audit_event(
                conn,
                trace_id=trace_id,
                actor=actor_id,
                event_type="DECISION_APPROVED_APPLIED",
                payload={
                    "approval_id": approval_id,
                    "approval_step": approval_step,
                    "exception_id": exception_id,
                    "proposal_id": prop_view.proposal_id,
                    "action": prop_view.proposal.action.value,
                    "applied_timecard_mutation": applied_mutation,
                    "pay_hours_delta": prop_view.pay_impact.total_hours_delta,
                    "actor_role": actor_role.value,
                },
            )

            detail = self._build_exception_detail(conn, exception_id, trace_id=trace_id)
            return DecisionResponse(
                exception=detail.exception,
                applied_to_timecard=True,
                status_message=(
                    "Approved and applied to employee timecard."
                    if applied_mutation
                    else "Human review disposition approved and recorded."
                ),
                approvals=detail.approvals,
                trace_id=trace_id,
            )

    def _apply_proposal_to_store(
        self,
        conn: sqlite3.Connection,
        *,
        proposal: Proposal,
        employee_id: str,
        work_date: str,
        now: str,
    ) -> bool:
        """Execute verified timecard update inside transaction (ONLY reachable from human Approval Gate)."""
        if proposal.action == ActionType.ADD_MISSING_PUNCH:
            assert isinstance(proposal.parameters, AddMissingPunchParams)
            new_pid = f"P-{uuid.uuid4().hex[:8].upper()}"
            conn.execute(
                """
                INSERT INTO punches (punch_id, employee_id, work_date, punch_type, timestamp, note, source, is_superseded, created_at)
                VALUES (?, ?, ?, ?, ?, NULL, 'APPROVED_PROPOSAL', 0, ?)
                """,
                (
                    new_pid,
                    employee_id,
                    work_date,
                    proposal.parameters.punch_type.value,
                    proposal.parameters.proposed_timestamp,
                    now,
                ),
            )
            return True

        if proposal.action == ActionType.ADJUST_PUNCH:
            assert isinstance(proposal.parameters, AdjustPunchParams)
            target_id = proposal.parameters.target_punch_id
            if proposal.parameters.new_timestamp is not None:
                conn.execute(
                    "UPDATE punches SET timestamp = ?, source = 'APPROVED_ADJUSTMENT' WHERE punch_id = ?",
                    (proposal.parameters.new_timestamp, target_id),
                )
            if proposal.parameters.mark_duplicate_superseded:
                conn.execute(
                    "UPDATE punches SET is_superseded = 1, source = 'APPROVED_ADJUSTMENT' WHERE punch_id = ?",
                    (target_id,),
                )
            return True

        if proposal.action == ActionType.INSERT_BREAK:
            assert isinstance(proposal.parameters, InsertBreakParams)
            bs_id = f"P-{uuid.uuid4().hex[:8].upper()}"
            be_id = f"P-{uuid.uuid4().hex[:8].upper()}"
            conn.execute(
                """
                INSERT INTO punches (punch_id, employee_id, work_date, punch_type, timestamp, note, source, is_superseded, created_at)
                VALUES (?, ?, ?, 'BREAK_START', ?, NULL, 'APPROVED_PROPOSAL', 0, ?)
                """,
                (bs_id, employee_id, work_date, proposal.parameters.break_start, now),
            )
            conn.execute(
                """
                INSERT INTO punches (punch_id, employee_id, work_date, punch_type, timestamp, note, source, is_superseded, created_at)
                VALUES (?, ?, ?, 'BREAK_END', ?, NULL, 'APPROVED_PROPOSAL', 0, ?)
                """,
                (be_id, employee_id, work_date, proposal.parameters.break_end, now),
            )
            return True

        return False

    def bulk_approve_low_impact(
        self,
        exception_ids: list[str],
        *,
        actor_id: str,
        actor_role: Role,
        comment: str,
        trace_id: str,
    ) -> BulkDecisionResponse:
        if actor_role == Role.EMPLOYEE:
            with self.db.connect() as conn:
                append_audit_event(
                    conn,
                    trace_id=trace_id,
                    actor=actor_id,
                    event_type="AUTHZ_DENIED",
                    payload={"attempted_bulk_ids": exception_ids, "actor_role": actor_role.value},
                )
            raise PermissionError("Employees cannot bulk-approve exceptions.")

        results: list[BulkDecisionItemResult] = []
        approved_count = 0
        skipped_count = 0

        for exc_id in exception_ids:
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM exceptions WHERE exception_id = ?", (exc_id,)
                ).fetchone()
                if row is None:
                    skipped_count += 1
                    results.append(
                        BulkDecisionItemResult(
                            exception_id=exc_id,
                            approved=False,
                            reason="Exception not found",
                            new_status=ExceptionStatus.OPEN,
                        )
                    )
                    continue
                summary = self._row_to_exception_summary(conn, row)

            if not summary.eligible_for_bulk_approve:
                skipped_count += 1
                results.append(
                    BulkDecisionItemResult(
                        exception_id=exc_id,
                        approved=False,
                        reason=(
                            "Not eligible for bulk approval (requires V1-V8 all green, "
                            "low pay impact, confidence >= 0.6, needs_human=false)."
                        ),
                        new_status=summary.status,
                    )
                )
                continue

            dec_res = self.record_decision(
                exc_id,
                decision=DecisionType.APPROVE,
                actor_id=actor_id,
                actor_role=actor_role,
                comment=comment,
                edited_proposal=None,
                trace_id=trace_id,
            )
            approved_count += 1
            results.append(
                BulkDecisionItemResult(
                    exception_id=exc_id,
                    approved=True,
                    reason="Approved and applied",
                    new_status=dec_res.exception.status,
                )
            )

        return BulkDecisionResponse(
            results=results,
            approved_count=approved_count,
            skipped_count=skipped_count,
            trace_id=trace_id,
        )

    # ------------------------ Metrics & Observability ------------------------

    def get_metrics(self, *, llm_provider: str, configured_model: str) -> MetricsResponse:
        with self.db.connect() as conn:
            total_punches = int(
                conn.execute("SELECT COUNT(*) AS c FROM punches").fetchone()["c"]
            )
            exc_rows = conn.execute("SELECT status, severity FROM exceptions").fetchall()
            by_status: dict[str, int] = {}
            by_severity: dict[str, int] = {}
            second_pending = 0
            for r in exc_rows:
                st = str(r["status"])
                sv = str(r["severity"])
                by_status[st] = by_status.get(st, 0) + 1
                by_severity[sv] = by_severity.get(sv, 0) + 1
                if st == ExceptionStatus.PENDING_SECOND_APPROVAL.value:
                    second_pending += 1

            prop_rows = conn.execute(
                "SELECT source, attempts, latency_ms, prompt_tokens, completion_tokens, all_blocking_passed "
                "FROM proposals"
            ).fetchall()
            by_source: dict[str, int] = {"AI": 0, "FALLBACK": 0}
            latencies: list[float] = []
            total_retries = 0
            prompt_tok = 0
            comp_tok = 0
            escaped_violations = 0
            for pr in prop_rows:
                src = str(pr["source"])
                by_source[src] = by_source.get(src, 0) + 1
                attempts = int(pr["attempts"])
                if attempts > 1:
                    total_retries += attempts - 1
                lat = float(pr["latency_ms"])
                if lat > 0:
                    latencies.append(lat)
                if pr["prompt_tokens"] is not None:
                    prompt_tok += int(pr["prompt_tokens"])
                if pr["completion_tokens"] is not None:
                    comp_tok += int(pr["completion_tokens"])
                if not bool(pr["all_blocking_passed"]):
                    escaped_violations += 1

            tel_rows = conn.execute(
                "SELECT failure_code, COUNT(*) AS c FROM validator_telemetry GROUP BY failure_code"
            ).fetchall()
            failures_by_code = {str(r["failure_code"]): int(r["c"]) for r in tel_rows}

            approvals_total = int(
                conn.execute("SELECT COUNT(*) AS c FROM approvals").fetchone()["c"]
            )
            audit_count = int(
                conn.execute("SELECT COUNT(*) AS c FROM audit_ledger").fetchone()["c"]
            )
            verify_res = verify_audit_chain(conn)

        return MetricsResponse(
            llm_provider=llm_provider,
            configured_model=configured_model,
            total_punches=total_punches,
            exceptions_total=len(exc_rows),
            exceptions_by_status=by_status,
            exceptions_by_severity=by_severity,
            proposals_total=len(prop_rows),
            proposals_by_source=by_source,
            validator_failures_by_code=failures_by_code,
            total_retries=total_retries,
            escaped_policy_violations=escaped_violations,
            approvals_total=approvals_total,
            second_approvals_pending=second_pending,
            latency_ms_p50=compute_percentile(latencies, 50.0),
            latency_ms_p95=compute_percentile(latencies, 95.0),
            total_prompt_tokens=prompt_tok,
            total_completion_tokens=comp_tok,
            audit_chain_length=audit_count,
            audit_chain_valid=verify_res.valid,
        )
