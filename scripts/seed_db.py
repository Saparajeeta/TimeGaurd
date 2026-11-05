#!/usr/bin/env python3
"""Initialize SQLite schema and load deterministic mock payroll period data."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import get_settings, load_policy  # noqa: E402
from app.store.database import Database  # noqa: E402
from app.store.seed import seed_demo_store  # noqa: E402


def main() -> int:
    settings = get_settings()
    policy = load_policy(settings.policy_path)
    db = Database(settings.db_path)
    counts = seed_demo_store(db, policy, pregenerate_proposals=True)
    print(f"Seeded {settings.db_path}: {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
