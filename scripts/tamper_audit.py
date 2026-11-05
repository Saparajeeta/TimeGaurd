#!/usr/bin/env python3
"""Demonstrate tamper detection on the SHA-256 hash-chained audit ledger.

Mutates one row's `payload_json` directly in SQLite (simulating an unauthorised DBA/disk edit)
and runs `verify_audit_chain` so verification visibly fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.audit.ledger import verify_audit_chain  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.store.database import Database  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Tamper one audit_ledger row and verify detection.")
    parser.add_argument("--db", type=str, default=None, help="Optional SQLite DB path override.")
    args = parser.parse_args()

    settings = get_settings()
    db_path = Path(args.db) if args.db else settings.db_path
    db = Database(db_path)

    with db.connect() as conn:
        before = verify_audit_chain(conn)
        print(f"[BEFORE TAMPER] valid={before.valid} ({before.message})")

        row = conn.execute(
            "SELECT id, payload_json FROM audit_ledger ORDER BY id ASC LIMIT 1 OFFSET 1"
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT id, payload_json FROM audit_ledger ORDER BY id ASC LIMIT 1"
            ).fetchone()
        if row is None:
            print("ERROR: audit_ledger is empty; run `python scripts/seed_db.py` first.")
            return 2

        target_id = int(row["id"])
        payload = json.loads(row["payload_json"])
        payload["tampered_by_script"] = "UNAUTHORISED_HOURS_EDIT"
        new_payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        conn.execute(
            "UPDATE audit_ledger SET payload_json = ? WHERE id = ?",
            (new_payload_json, target_id),
        )

    with db.connect() as conn:
        after = verify_audit_chain(conn)
        print(f"[AFTER TAMPER ] valid={after.valid} broken_at_id={after.broken_at_id}")
        print(f"                message: {after.message}")

    return 0 if not after.valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
