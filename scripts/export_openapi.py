#!/usr/bin/env python3
"""Export frozen OpenAPI specification (`openapi.json`) and Proposal JSON Schema, or verify no drift."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.api.main import create_app  # noqa: E402
from app.schemas.proposal import Proposal  # noqa: E402


def build_specs() -> tuple[str, str]:
    app = create_app(auto_seed_if_empty=False)
    openapi_dict = app.openapi()
    openapi_text = json.dumps(openapi_dict, indent=2, sort_keys=True) + "\n"

    proposal_schema = Proposal.model_json_schema()
    proposal_text = json.dumps(proposal_schema, indent=2, sort_keys=True) + "\n"
    return openapi_text, proposal_text


def main() -> int:
    parser = argparse.ArgumentParser(description="Export or verify OpenAPI & Proposal JSON Schema.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify committed openapi.json and proposal.schema.json match code without modifying files.",
    )
    args = parser.parse_args()

    openapi_path = REPO_ROOT / "openapi.json"
    proposal_schema_path = REPO_ROOT / "backend" / "app" / "schemas" / "json" / "proposal.schema.json"

    openapi_text, proposal_text = build_specs()

    if args.check:
        drifted = False
        if not openapi_path.exists() or openapi_path.read_text(encoding="utf-8") != openapi_text:
            print("ERROR: openapi.json has drifted from FastAPI routes/models!", file=sys.stderr)
            drifted = True
        if (
            not proposal_schema_path.exists()
            or proposal_schema_path.read_text(encoding="utf-8") != proposal_text
        ):
            print("ERROR: proposal.schema.json has drifted from Pydantic Proposal model!", file=sys.stderr)
            drifted = True
        if drifted:
            return 1
        print("OK: openapi.json and proposal.schema.json match current schemas with zero drift.")
        return 0

    openapi_path.write_text(openapi_text, encoding="utf-8")
    proposal_schema_path.parent.mkdir(parents=True, exist_ok=True)
    proposal_schema_path.write_text(proposal_text, encoding="utf-8")
    print(f"Exported {openapi_path} and {proposal_schema_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
