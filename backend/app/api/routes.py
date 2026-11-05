"""FastAPI route definitions implementing frozen Phase 0 OpenAPI contracts."""

from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.audit.ledger import list_audit_events, verify_audit_chain
from app.config import PolicyDocument, Settings
from app.llm.client import build_llm_client
from app.observability import new_trace_id
from app.schemas.api import (
    AuditListResponse,
    AuditVerifyResponse,
    BulkDecisionRequest,
    BulkDecisionResponse,
    DecisionRequest,
    DecisionResponse,
    ExceptionDetailResponse,
    ExceptionListResponse,
    MetricsResponse,
    ProposeRequest,
    PunchCreateRequest,
    PunchIngestResponse,
)
from app.schemas.domain import EmployeeRecord
from app.store.repository import TimeGuardRepository
from app.store.seed import seed_demo_store

from .security import ActorContext, get_actor_context

router = APIRouter()


def _get_repo(request: Request) -> TimeGuardRepository:
    return request.app.state.repo


def _get_settings(request: Request) -> Settings:
    return request.app.state.settings


def _get_policy(request: Request) -> PolicyDocument:
    return request.app.state.policy


@router.get("/health", tags=["system"])
def health_check(settings: Settings = Depends(_get_settings)) -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "TimeGuard API",
        "llm_provider": settings.llm_provider,
        "configured_model": settings.ollama_model if settings.llm_provider == "ollama" else "mock-governed-proposer-v1",
    }


@router.get("/policy", response_model=PolicyDocument, tags=["policy"])
def get_policy_config(policy: PolicyDocument = Depends(_get_policy)) -> PolicyDocument:
    return policy


@router.get("/employees", response_model=list[EmployeeRecord], tags=["timecards"])
def get_employees(repo: TimeGuardRepository = Depends(_get_repo)) -> list[EmployeeRecord]:
    return repo.list_employees()


@router.post(
    "/punches",
    response_model=PunchIngestResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["punches"],
)
def ingest_punch(
    payload: PunchCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    repo: TimeGuardRepository = Depends(_get_repo),
) -> PunchIngestResponse:
    trace_id = new_trace_id()
    try:
        return repo.ingest_punch(payload, actor_id=actor.actor_id, trace_id=trace_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.get("/exceptions", response_model=ExceptionListResponse, tags=["exceptions"])
def list_exceptions(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    severity: Optional[str] = Query(default=None),
    repo: TimeGuardRepository = Depends(_get_repo),
) -> ExceptionListResponse:
    items = repo.list_exceptions(status=status_filter, severity=severity)
    return ExceptionListResponse(items=items, total=len(items))


@router.get(
    "/exceptions/{id}",
    response_model=ExceptionDetailResponse,
    tags=["exceptions"],
)
def get_exception(
    id: str,
    repo: TimeGuardRepository = Depends(_get_repo),
) -> ExceptionDetailResponse:
    trace_id = new_trace_id()
    try:
        return repo.get_exception_detail(id, trace_id=trace_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/exceptions/{id}/propose",
    response_model=ExceptionDetailResponse,
    tags=["exceptions"],
)
def propose_exception_fix(
    id: str,
    body: Optional[ProposeRequest] = None,
    actor: ActorContext = Depends(get_actor_context),
    repo: TimeGuardRepository = Depends(_get_repo),
    settings: Settings = Depends(_get_settings),
) -> ExceptionDetailResponse:
    req = body or ProposeRequest()
    trace_id = new_trace_id()

    fault_mode = req.demo_fault_mode if settings.demo_controls else None
    force = req.force_regenerate or (fault_mode is not None)
    llm_client = build_llm_client(settings=settings, fault_mode=fault_mode)

    try:
        return repo.generate_proposal_for_exception(
            id,
            llm_client=llm_client,
            actor_id=actor.actor_id,
            trace_id=trace_id,
            force_regenerate=force,
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/exceptions/bulk-decision",
    response_model=BulkDecisionResponse,
    tags=["exceptions"],
)
def bulk_approve_exceptions(
    body: BulkDecisionRequest,
    actor: ActorContext = Depends(get_actor_context),
    repo: TimeGuardRepository = Depends(_get_repo),
) -> BulkDecisionResponse:
    trace_id = new_trace_id()
    try:
        return repo.bulk_approve_low_impact(
            body.exception_ids,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            comment=body.comment,
            trace_id=trace_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/exceptions/{id}/decision",
    response_model=DecisionResponse,
    tags=["exceptions"],
)
def submit_exception_decision(
    id: str,
    body: DecisionRequest,
    actor: ActorContext = Depends(get_actor_context),
    repo: TimeGuardRepository = Depends(_get_repo),
) -> DecisionResponse:
    trace_id = new_trace_id()
    try:
        return repo.record_decision(
            id,
            decision=body.decision,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            comment=body.comment,
            edited_proposal=body.edited_proposal,
            trace_id=trace_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.get("/audit", response_model=AuditListResponse, tags=["audit"])
def get_audit_log(
    limit: int = Query(default=200, ge=1, le=1000),
    repo: TimeGuardRepository = Depends(_get_repo),
) -> AuditListResponse:
    with repo.db.connect() as conn:
        entries = list_audit_events(conn, limit=limit)
        total = int(conn.execute("SELECT COUNT(*) AS c FROM audit_ledger").fetchone()["c"])
    return AuditListResponse(entries=entries, total=total)


@router.get("/audit/verify", response_model=AuditVerifyResponse, tags=["audit"])
def verify_audit(repo: TimeGuardRepository = Depends(_get_repo)) -> AuditVerifyResponse:
    with repo.db.connect() as conn:
        return verify_audit_chain(conn)


@router.get("/metrics", response_model=MetricsResponse, tags=["observability"])
def get_metrics(
    repo: TimeGuardRepository = Depends(_get_repo),
    settings: Settings = Depends(_get_settings),
) -> MetricsResponse:
    configured_model = (
        settings.ollama_model
        if settings.llm_provider == "ollama"
        else "mock-governed-proposer-v1"
    )
    return repo.get_metrics(
        llm_provider=settings.llm_provider,
        configured_model=configured_model,
    )


@router.post("/demo/tamper-audit", tags=["demo"])
def demo_tamper_audit_row(
    repo: TimeGuardRepository = Depends(_get_repo),
    settings: Settings = Depends(_get_settings),
) -> dict[str, Any]:
    """Demo-only helper mirroring `scripts/tamper_audit.py` so tamper detection can be shown in-browser."""
    if not settings.demo_controls:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Demo controls disabled.")
    with repo.db.connect() as conn:
        target = conn.execute(
            "SELECT id, payload_json FROM audit_ledger ORDER BY id DESC LIMIT 1 OFFSET 1"
        ).fetchone()
        if target is None:
            target = conn.execute(
                "SELECT id, payload_json FROM audit_ledger ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if target is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Audit ledger is empty.")

        row_id = int(target["id"])
        try:
            mutated = json.loads(target["payload_json"])
        except json.JSONDecodeError:
            mutated = {}
        mutated["_unauthorized_db_edit"] = "TAMPERED_PAY_HOURS_99.0"
        tampered_json = json.dumps(mutated, sort_keys=True, separators=(",", ":"))
        conn.execute(
            "UPDATE audit_ledger SET payload_json = ? WHERE id = ?",
            (tampered_json, row_id),
        )
    return {
        "tampered_row_id": row_id,
        "message": f"Mutated payload_json on audit row #{row_id} without updating hash chain.",
    }


@router.post("/demo/reset", tags=["demo"])
def demo_reset_database(
    repo: TimeGuardRepository = Depends(_get_repo),
    policy: PolicyDocument = Depends(_get_policy),
    settings: Settings = Depends(_get_settings),
) -> dict[str, Any]:
    """Reset and re-seed demo database to pristine verified state."""
    if not settings.demo_controls:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Demo controls disabled.")
    counts = seed_demo_store(repo.db, policy, pregenerate_proposals=True)
    return {"status": "reseeded", "counts": counts}
