"""FastAPI application factory for TimeGuard."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import PolicyDocument, Settings, get_settings, load_policy
from app.store.database import Database
from app.store.repository import TimeGuardRepository
from app.store.seed import seed_demo_store

from .routes import router
from .security import SafetyGuardMiddleware


def create_app(
    settings: Settings | None = None,
    policy: PolicyDocument | None = None,
    auto_seed_if_empty: bool = True,
) -> FastAPI:
    cfg = settings or get_settings()
    pol = policy or load_policy(cfg.policy_path)
    db = Database(cfg.db_path)
    repo = TimeGuardRepository(db, pol)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        if auto_seed_if_empty and not repo.list_employees():
            seed_demo_store(db, pol, pregenerate_proposals=True)
        yield

    fastapi_app = FastAPI(
        title="TimeGuard Governed Payroll Exception API",
        version="0.1.0",
        description=(
            "Governed AI agent prototype for resolving timecard exceptions before payroll cutoff. "
            "The AI only proposes, deterministic Python verifies (V1-V8), a human approves, "
            "and every event is recorded in a SHA-256 hash-chained audit ledger."
        ),
        lifespan=lifespan,
    )

    fastapi_app.state.settings = cfg
    fastapi_app.state.policy = pol
    fastapi_app.state.db = db
    fastapi_app.state.repo = repo

    fastapi_app.add_middleware(
        SafetyGuardMiddleware,
        max_request_bytes=cfg.max_request_bytes,
        rate_limit_per_minute=cfg.rate_limit_per_minute,
    )
    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    fastapi_app.include_router(router)
    return fastapi_app


app = create_app()
