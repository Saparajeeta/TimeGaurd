# CLAUDE.md — TimeGuard Development Instructions

See `.cursorrules` for full architectural invariants.

## Quick Commands
- `make dev` — Start FastAPI backend (`:8000`) and Vite React frontend (`:5173`)
- `make seed` — Initialize SQLite database and load deterministic mock payroll period data
- `make test` — Run full `pytest` suite (rules, boundaries, overnight shifts, V1–V8, property tests, audit tamper, injection, OpenAPI drift)
- `make openapi` — Export `openapi.json` and JSON Schemas from FastAPI / Pydantic v2 contracts
- `make eval` — Run `scripts/eval.py` across `data/eval_cases.jsonl` and write `reports/eval_report.md`

## Core Architecture
`POST /punches` -> `Rules Engine` (`backend/app/rules/engine.py`) -> `Exception Store` -> `Context Builder` (`backend/app/llm/context_builder.py`) -> `LLMClient` (`OllamaClient` | `MockLLMClient`) -> `Validator Harness V1–V8` (`backend/app/validator/harness.py`, max 2 retries -> deterministic `Fallback`) -> `Approval Gate` (`POST /exceptions/{id}/decision`, 2nd approver on high pay impact) -> `Timecard Store` + `Hash-Chained Audit Ledger` (`backend/app/audit/ledger.py`).
