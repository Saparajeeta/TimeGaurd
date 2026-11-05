"""SQLite schema and connection management for TimeGuard mock HCM store."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS employees (
    employee_id TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    department TEXT NOT NULL,
    role_title TEXT NOT NULL,
    hourly_rate REAL NOT NULL CHECK (hourly_rate > 0)
);

CREATE TABLE IF NOT EXISTS shifts (
    shift_id TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employees(employee_id),
    work_date TEXT NOT NULL,
    scheduled_start TEXT NOT NULL,
    scheduled_end TEXT NOT NULL,
    scheduled_break_minutes INTEGER NOT NULL DEFAULT 30
);

CREATE INDEX IF NOT EXISTS idx_shifts_emp_date ON shifts(employee_id, work_date);

CREATE TABLE IF NOT EXISTS punches (
    punch_id TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employees(employee_id),
    work_date TEXT NOT NULL,
    punch_type TEXT NOT NULL CHECK (punch_type IN ('IN', 'OUT', 'BREAK_START', 'BREAK_END')),
    timestamp TEXT NOT NULL,
    note TEXT,
    source TEXT NOT NULL DEFAULT 'CLOCK_TERMINAL',
    is_superseded INTEGER NOT NULL DEFAULT 0 CHECK (is_superseded IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_punches_emp_date ON punches(employee_id, work_date);

CREATE TABLE IF NOT EXISTS exceptions (
    exception_id TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employees(employee_id),
    work_date TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    rule_name TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW')),
    status TEXT NOT NULL CHECK (status IN (
        'OPEN', 'PROPOSED', 'PENDING_SECOND_APPROVAL', 'RESOLVED', 'ESCALATED', 'REJECTED'
    )),
    payroll_cutoff_at TEXT NOT NULL,
    evidence_punch_ids_json TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    requires_second_approver INTEGER NOT NULL DEFAULT 0,
    first_approved_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(employee_id, work_date, rule_id)
);

CREATE INDEX IF NOT EXISTS idx_exceptions_status ON exceptions(status, severity, payroll_cutoff_at);

CREATE TABLE IF NOT EXISTS proposals (
    proposal_id TEXT PRIMARY KEY,
    exception_id TEXT NOT NULL REFERENCES exceptions(exception_id),
    proposal_json TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('AI', 'FALLBACK')),
    model_name TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    retry_errors_json TEXT NOT NULL DEFAULT '[]',
    latency_ms REAL NOT NULL DEFAULT 0.0,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    validator_checks_json TEXT NOT NULL,
    all_blocking_passed INTEGER NOT NULL DEFAULT 1,
    requires_second_approver INTEGER NOT NULL DEFAULT 0,
    warning_banner TEXT,
    pay_impact_json TEXT NOT NULL,
    is_current INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_proposals_exc_current ON proposals(exception_id, is_current);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    exception_id TEXT NOT NULL REFERENCES exceptions(exception_id),
    proposal_id TEXT REFERENCES proposals(proposal_id),
    actor_id TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('APPROVE', 'EDIT', 'REJECT')),
    approval_step INTEGER NOT NULL DEFAULT 1,
    comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS validator_telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    exception_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    failure_code TEXT NOT NULL,
    details TEXT NOT NULL
);
"""


class Database:
    """Lightweight SQLite wrapper. Deterministic repositories only; never passed to LLM."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def reset_all(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                DELETE FROM validator_telemetry;
                DELETE FROM approvals;
                DELETE FROM proposals;
                DELETE FROM exceptions;
                DELETE FROM punches;
                DELETE FROM shifts;
                DELETE FROM employees;
                DELETE FROM audit_ledger;
                DELETE FROM sqlite_sequence WHERE name IN ('audit_ledger', 'validator_telemetry');
                """
            )
