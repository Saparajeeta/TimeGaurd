"""Append-only SHA-256 hash-chained audit ledger implementation."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from app.observability import sanitize_for_log, utc_now_iso
from app.schemas.api import AuditEntryView, AuditVerifyResponse

GENESIS_HASH = "0" * 64


def canonicalize_payload(payload: dict[str, Any]) -> str:
    """Produce deterministic canonical JSON string with raw employee notes scrubbed."""
    safe_payload = sanitize_for_log(payload)
    return json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_entry_hash(
    prev_hash: str,
    ts: str,
    trace_id: str,
    actor: str,
    event_type: str,
    canonical_payload_json: str,
) -> str:
    """Compute sha256(prev_hash + canonical envelope)."""
    envelope = f"{prev_hash}|{ts}|{trace_id}|{actor}|{event_type}|{canonical_payload_json}"
    return hashlib.sha256(envelope.encode("utf-8")).hexdigest()


def append_audit_event(
    conn: sqlite3.Connection,
    *,
    trace_id: str,
    actor: str,
    event_type: str,
    payload: dict[str, Any],
    ts: str | None = None,
) -> AuditEntryView:
    event_ts = ts or utc_now_iso()
    last_row = conn.execute(
        "SELECT hash FROM audit_ledger ORDER BY id DESC LIMIT 1"
    ).fetchone()
    prev_hash = str(last_row["hash"]) if last_row else GENESIS_HASH
    payload_json = canonicalize_payload(payload)
    digest = compute_entry_hash(
        prev_hash=prev_hash,
        ts=event_ts,
        trace_id=trace_id,
        actor=actor,
        event_type=event_type,
        canonical_payload_json=payload_json,
    )
    cursor = conn.execute(
        """
        INSERT INTO audit_ledger (ts, trace_id, actor, event_type, payload_json, prev_hash, hash)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (event_ts, trace_id, actor, event_type, payload_json, prev_hash, digest),
    )
    row_id = int(cursor.lastrowid)
    return AuditEntryView(
        id=row_id,
        ts=event_ts,
        trace_id=trace_id,
        actor=actor,
        event_type=event_type,
        payload=json.loads(payload_json),
        prev_hash=prev_hash,
        hash=digest,
    )


def list_audit_events(conn: sqlite3.Connection, limit: int = 200) -> list[AuditEntryView]:
    rows = conn.execute(
        "SELECT id, ts, trace_id, actor, event_type, payload_json, prev_hash, hash "
        "FROM audit_ledger ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    result: list[AuditEntryView] = []
    for row in rows:
        try:
            parsed = json.loads(row["payload_json"])
            if not isinstance(parsed, dict):
                parsed = {"_raw_corrupted": str(row["payload_json"])}
        except json.JSONDecodeError:
            parsed = {"_raw_corrupted": str(row["payload_json"])}
        result.append(
            AuditEntryView(
                id=int(row["id"]),
                ts=str(row["ts"]),
                trace_id=str(row["trace_id"]),
                actor=str(row["actor"]),
                event_type=str(row["event_type"]),
                payload=parsed,
                prev_hash=str(row["prev_hash"]),
                hash=str(row["hash"]),
            )
        )
    return result


def verify_audit_chain(conn: sqlite3.Connection) -> AuditVerifyResponse:
    rows = conn.execute(
        "SELECT id, ts, trace_id, actor, event_type, payload_json, prev_hash, hash "
        "FROM audit_ledger ORDER BY id ASC"
    ).fetchall()

    expected_prev = GENESIS_HASH
    checked = 0
    for row in rows:
        checked += 1
        row_id = int(row["id"])
        actual_prev = str(row["prev_hash"])
        if actual_prev != expected_prev:
            return AuditVerifyResponse(
                valid=False,
                checked_entries=checked,
                broken_at_id=row_id,
                expected_hash=expected_prev,
                actual_hash=actual_prev,
                message=(
                    f"Chain link broken at audit entry #{row_id}: "
                    f"stored prev_hash ({actual_prev[:12]}...) != previous row hash ({expected_prev[:12]}...)."
                ),
            )

        recomputed = compute_entry_hash(
            prev_hash=actual_prev,
            ts=str(row["ts"]),
            trace_id=str(row["trace_id"]),
            actor=str(row["actor"]),
            event_type=str(row["event_type"]),
            canonical_payload_json=str(row["payload_json"]),
        )
        stored_hash = str(row["hash"])
        if recomputed != stored_hash:
            return AuditVerifyResponse(
                valid=False,
                checked_entries=checked,
                broken_at_id=row_id,
                expected_hash=recomputed,
                actual_hash=stored_hash,
                message=(
                    f"Tamper detected at audit entry #{row_id}: "
                    f"recomputed SHA-256 ({recomputed[:12]}...) != stored hash ({stored_hash[:12]}...)."
                ),
            )
        expected_prev = stored_hash

    return AuditVerifyResponse(
        valid=True,
        checked_entries=checked,
        broken_at_id=None,
        expected_hash=None,
        actual_hash=None,
        message=f"Audit hash chain verified intact across {checked} entries.",
    )
