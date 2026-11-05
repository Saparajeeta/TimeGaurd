"""End-to-end API, RBAC role checks, second-approver gate, audit tamper detection, rate-limit, and OpenAPI drift tests."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.config import Settings, load_policy
from app.schemas.proposal import Proposal

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_test_client(tmp_path: Path, rate_limit: int = 500) -> TestClient:
    settings = Settings(
        db_path=tmp_path / "test_timeguard.db",
        policy_path=REPO_ROOT / "config" / "policy.json",
        llm_provider="mock",
        ollama_base_url="http://localhost:11434",
        ollama_model="qwen2.5:7b-instruct",
        ollama_temperature=0.1,
        ollama_timeout_seconds=10.0,
        rate_limit_per_minute=rate_limit,
        max_request_bytes=4096,
        max_note_chars=500,
        demo_controls=True,
    )
    app = create_app(settings=settings, policy=load_policy(settings.policy_path), auto_seed_if_empty=True)
    return TestClient(app)


def test_e2e_punch_to_exception_propose_approve_and_audit_verify(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        # 1. Seeded inbox is available and sorted by severity then cutoff
        exc_resp = client.get("/exceptions")
        assert exc_resp.status_code == 200
        items = exc_resp.json()["items"]
        assert len(items) > 0

        # 2. Ingest a new punch on a brand new date -> triggers R-MISSED-OUT
        ingest = client.post(
            "/punches",
            headers={"X-Actor-Role": "employee", "X-Actor-Id": "EMP-1001"},
            json={
                "employee_id": "EMP-1001",
                "punch_type": "IN",
                "timestamp": "2026-11-05T09:02:00",
                "note": "Morning clock in",
            },
        )
        assert ingest.status_code == 201
        detected = ingest.json()["detected_exceptions"]
        assert any(d["rule_id"] == "R-MISSED-OUT" for d in detected)
        new_exc_id = next(d["exception_id"] for d in detected if d["rule_id"] == "R-MISSED-OUT")

        # 3. Propose resolution
        prop_resp = client.post(
            f"/exceptions/{new_exc_id}/propose",
            headers={"X-Actor-Role": "manager", "X-Actor-Id": "MGR-01"},
            json={"force_regenerate": True},
        )
        assert prop_resp.status_code == 200
        detail = prop_resp.json()
        assert detail["current_proposal"] is not None
        assert detail["current_proposal"]["all_blocking_passed"] is True

        # 4. Employee CANNOT approve (HTTP 403)
        denied = client.post(
            f"/exceptions/{new_exc_id}/decision",
            headers={"X-Actor-Role": "employee", "X-Actor-Id": "EMP-1001"},
            json={"decision": "APPROVE", "comment": "Trying to self-approve"},
        )
        assert denied.status_code == 403

        # 5. Manager approves -> RESOLVED
        approved = client.post(
            f"/exceptions/{new_exc_id}/decision",
            headers={"X-Actor-Role": "manager", "X-Actor-Id": "MGR-01"},
            json={"decision": "APPROVE", "comment": "Confirmed departure with store lead"},
        )
        assert approved.status_code == 200
        assert approved.json()["exception"]["status"] == "RESOLVED"

        # 6. Verify audit ledger chain is intact
        verify_ok = client.get("/audit/verify")
        assert verify_ok.status_code == 200
        assert verify_ok.json()["valid"] is True

        # 7. Tamper one audit row -> verification visibly fails!
        tamper = client.post("/demo/tamper-audit")
        assert tamper.status_code == 200
        verify_bad = client.get("/audit/verify")
        assert verify_bad.status_code == 200
        assert verify_bad.json()["valid"] is False
        assert verify_bad.json()["broken_at_id"] == tamper.json()["tampered_row_id"]


def test_second_approver_two_person_integrity_and_bulk_approve(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        items = client.get("/exceptions").json()["items"]

        # Find a high-impact item needing 2nd approval (EMP-1002 weekly/daily OT)
        high_impact = next(i for i in items if i["requires_second_approver"])
        exc_id = high_impact["exception_id"]

        # Step 1: MGR-01 approves -> moves to PENDING_SECOND_APPROVAL (not yet RESOLVED)
        step1 = client.post(
            f"/exceptions/{exc_id}/decision",
            headers={"X-Actor-Role": "manager", "X-Actor-Id": "MGR-01"},
            json={"decision": "APPROVE", "comment": "Step 1 manager sign-off"},
        )
        assert step1.status_code == 200
        assert step1.json()["exception"]["status"] == "PENDING_SECOND_APPROVAL"
        assert step1.json()["applied_to_timecard"] is False

        # Same manager MGR-01 tries to approve step 2 -> 409 Conflict!
        same_actor = client.post(
            f"/exceptions/{exc_id}/decision",
            headers={"X-Actor-Role": "manager", "X-Actor-Id": "MGR-01"},
            json={"decision": "APPROVE", "comment": "Trying to approve twice"},
        )
        assert same_actor.status_code == 409

        # Payroll admin PAY-01 completes step 2 -> RESOLVED!
        step2 = client.post(
            f"/exceptions/{exc_id}/decision",
            headers={"X-Actor-Role": "payroll_admin", "X-Actor-Id": "PAY-01"},
            json={"decision": "APPROVE", "comment": "Step 2 payroll sign-off"},
        )
        assert step2.status_code == 200
        assert step2.json()["exception"]["status"] == "RESOLVED"
        assert step2.json()["applied_to_timecard"] is True

        # Bulk approve: pass a mix of eligible low-impact items and an escalated item
        refreshed = client.get("/exceptions").json()["items"]
        bulk_eligible = [i["exception_id"] for i in refreshed if i["eligible_for_bulk_approve"]]
        non_eligible = [
            i["exception_id"]
            for i in refreshed
            if not i["eligible_for_bulk_approve"] and i["status"] != "RESOLVED"
        ]
        assert len(bulk_eligible) >= 2

        bulk_res = client.post(
            "/exceptions/bulk-decision",
            headers={"X-Actor-Role": "manager", "X-Actor-Id": "MGR-02"},
            json={"exception_ids": [*bulk_eligible, *non_eligible[:1]]},
        )
        assert bulk_res.status_code == 200
        body = bulk_res.json()
        assert body["approved_count"] == len(bulk_eligible)
        assert body["skipped_count"] == 1


def test_manager_edit_revalidates_and_metrics_endpoint(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        items = client.get("/exceptions").json()["items"]
        emp1001_missed = next(
            i for i in items if i["employee_id"] == "EMP-1001" and i["rule_id"] == "R-MISSED-OUT"
        )
        exc_id = emp1001_missed["exception_id"]

        # Invalid manager edit (+3 hours outside correction window) -> rejected with 422!
        bad_edit = {
            "decision": "EDIT",
            "comment": "Invalid edit outside window",
            "edited_proposal": {
                "exception_id": exc_id,
                "action": "ADD_MISSING_PUNCH",
                "parameters": {
                    "punch_type": "OUT",
                    "proposed_timestamp": "2026-11-04T20:30:00",
                },
                "rationale": "Edited to 20:30.",
                "cited_rule_ids": ["R-MISSED-OUT"],
                "evidence_punch_ids": ["P-1001-A"],
                "confidence": 1.0,
                "needs_human": False,
            },
        }
        res_bad = client.post(
            f"/exceptions/{exc_id}/decision",
            headers={"X-Actor-Role": "manager", "X-Actor-Id": "MGR-01"},
            json=bad_edit,
        )
        assert res_bad.status_code == 422

        # Valid manager edit (17:05 within +/- 15m window) -> accepted and applied!
        good_edit = {
            "decision": "EDIT",
            "comment": "Employee left at 17:05 after locking register",
            "edited_proposal": {
                "exception_id": exc_id,
                "action": "ADD_MISSING_PUNCH",
                "parameters": {
                    "punch_type": "OUT",
                    "proposed_timestamp": "2026-11-04T17:05:00",
                },
                "rationale": "Manager verified 17:05 departure at register close.",
                "cited_rule_ids": ["R-MISSED-OUT"],
                "evidence_punch_ids": ["P-1001-A"],
                "confidence": 1.0,
                "needs_human": False,
            },
        }
        res_good = client.post(
            f"/exceptions/{exc_id}/decision",
            headers={"X-Actor-Role": "manager", "X-Actor-Id": "MGR-01"},
            json=good_edit,
        )
        assert res_good.status_code == 200
        assert res_good.json()["exception"]["status"] == "RESOLVED"

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        mdata = metrics.json()
        assert mdata["escaped_policy_violations"] == 0
        assert mdata["audit_chain_valid"] is True


def test_payload_size_limit_and_rate_limiting(tmp_path: Path) -> None:
    with _make_test_client(tmp_path, rate_limit=3) as client:
        # Payload > 4096 bytes -> 413
        huge = "x" * 5000
        r413 = client.post(
            "/punches",
            content=huge,
            headers={"Content-Type": "application/json", "X-Actor-Id": "SIZE-TEST"},
        )
        assert r413.status_code == 413

        # Rate limit of 3 req/min for actor RL-TEST -> 4th request returns 429
        for _ in range(3):
            ok = client.get("/health", headers={"X-Actor-Id": "RL-TEST"})
            assert ok.status_code == 200
        r429 = client.get("/health", headers={"X-Actor-Id": "RL-TEST"})
        assert r429.status_code == 429


def test_openapi_and_proposal_schema_have_not_drifted() -> None:
    app = create_app(auto_seed_if_empty=False)
    expected_openapi = json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"
    committed_openapi = (REPO_ROOT / "openapi.json").read_text(encoding="utf-8")
    assert committed_openapi == expected_openapi, (
        "openapi.json has drifted! Run `python scripts/export_openapi.py`."
    )

    expected_prop = json.dumps(Proposal.model_json_schema(), indent=2, sort_keys=True) + "\n"
    committed_prop = (
        REPO_ROOT / "backend" / "app" / "schemas" / "json" / "proposal.schema.json"
    ).read_text(encoding="utf-8")
    assert committed_prop == expected_prop
