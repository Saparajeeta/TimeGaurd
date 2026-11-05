"""Environment-driven settings and policy loader for TimeGuard."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parents[2]


class RulePolicyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    severity: str
    description: str
    parameter_keys: list[str] = Field(default_factory=list)
    allowed_actions: list[str]


class PolicyParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grace_minutes: int = Field(ge=0, le=60)
    dup_punch_minutes: int = Field(ge=1, le=30)
    max_daily_hours: float = Field(gt=0, le=24)
    weekly_ot_threshold_hours: float = Field(gt=0, le=168)
    break_after_hours: float = Field(gt=0, le=24)
    min_break_minutes: int = Field(ge=5, le=120)
    min_rest_gap_hours: float = Field(ge=0, le=24)
    max_punch_correction_minutes: int = Field(ge=1, le=180)
    high_impact_threshold_hours: float = Field(gt=0, le=24)
    high_impact_ot_hours: float = Field(ge=0, le=24)
    min_confidence_threshold: float = Field(ge=0.0, le=1.0)
    ot_multiplier: float = Field(ge=1.0, le=3.0)


class PolicyDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_id: str
    version: str
    effective_date: str
    disclaimer: str
    parameters: PolicyParameters
    rules: dict[str, RulePolicyConfig]


@dataclass(frozen=True)
class Settings:
    db_path: Path
    policy_path: Path
    llm_provider: str
    ollama_base_url: str
    ollama_model: str
    ollama_temperature: float
    ollama_timeout_seconds: float
    rate_limit_per_minute: int
    max_request_bytes: int
    max_note_chars: int
    demo_controls: bool


def _resolve_path(raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (REPO_ROOT / p).resolve()


def _load_dotenv_file(dotenv_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not dotenv_path.exists():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        cleaned_val = val.strip().strip('"').strip("'")
        values[key.strip()] = cleaned_val
    return values


def _env(key: str, default: str, dotenv_vals: dict[str, str]) -> str:
    if key in os.environ:
        return os.environ[key]
    return dotenv_vals.get(key, default)


def get_settings() -> Settings:
    dotenv_vals = _load_dotenv_file(REPO_ROOT / ".env")
    return Settings(
        db_path=_resolve_path(_env("TIMEGUARD_DB_PATH", "data/timeguard.db", dotenv_vals)),
        policy_path=_resolve_path(_env("TIMEGUARD_POLICY_PATH", "config/policy.json", dotenv_vals)),
        llm_provider=_env("TIMEGUARD_LLM_PROVIDER", "mock", dotenv_vals).strip().lower(),
        ollama_base_url=_env("OLLAMA_BASE_URL", "http://localhost:11434", dotenv_vals).rstrip("/"),
        ollama_model=_env("OLLAMA_MODEL", "qwen2.5:7b-instruct", dotenv_vals).strip(),
        ollama_temperature=float(_env("OLLAMA_TEMPERATURE", "0.1", dotenv_vals)),
        ollama_timeout_seconds=float(_env("OLLAMA_TIMEOUT_SECONDS", "45", dotenv_vals)),
        rate_limit_per_minute=int(_env("TIMEGUARD_RATE_LIMIT_PER_MINUTE", "180", dotenv_vals)),
        max_request_bytes=int(_env("TIMEGUARD_MAX_REQUEST_BYTES", "32768", dotenv_vals)),
        max_note_chars=int(_env("TIMEGUARD_MAX_NOTE_CHARS", "500", dotenv_vals)),
        demo_controls=_env("TIMEGUARD_DEMO_CONTROLS", "true", dotenv_vals).lower()
        in {"1", "true", "yes"},
    )


def load_policy(policy_path: Path | None = None) -> PolicyDocument:
    target = policy_path or get_settings().policy_path
    data: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
    return PolicyDocument.model_validate(data)
