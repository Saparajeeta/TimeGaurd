"""Structured JSON logging, trace IDs, privacy-safe note hashing, and percentile helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import sys
import uuid
from datetime import datetime, timezone
from typing import Any, Optional


def new_trace_id() -> str:
    return f"trc-{uuid.uuid4().hex[:16]}"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def hash_employee_note(note: Optional[str]) -> Optional[str]:
    """Hash employee note so raw untrusted free text is never emitted to logs."""
    if note is None or note == "":
        return None
    digest = hashlib.sha256(note.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}(len={len(note)})"


def sanitize_for_log(data: dict[str, Any]) -> dict[str, Any]:
    """Recursively scrub raw `note` fields and replace with SHA-256 hash metadata."""
    scrubbed: dict[str, Any] = {}
    for key, value in data.items():
        if key in {"note", "employee_note", "raw_note"} and isinstance(value, str):
            scrubbed["note_hash"] = hash_employee_note(value)
        elif key in {"full_name", "employee_name"}:
            # Never emit PII names to structured telemetry logs
            continue
        elif isinstance(value, dict):
            scrubbed[key] = sanitize_for_log(value)
        elif isinstance(value, list):
            scrubbed[key] = [
                sanitize_for_log(item) if isinstance(item, dict) else item for item in value
            ]
        else:
            scrubbed[key] = value
    return scrubbed


class StructuredJsonLogger:
    def __init__(self, name: str = "timeguard") -> None:
        self._logger = logging.getLogger(name)
        if not self._logger.handlers:
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)
            self._logger.setLevel(logging.INFO)
            self._logger.propagate = False

    def info(self, event: str, trace_id: str, **fields: Any) -> str:
        record = {
            "ts": utc_now_iso(),
            "level": "INFO",
            "event": event,
            "trace_id": trace_id,
            **sanitize_for_log(fields),
        }
        serialized = json.dumps(record, sort_keys=True)
        self._logger.info(serialized)
        return serialized

    def warning(self, event: str, trace_id: str, **fields: Any) -> str:
        record = {
            "ts": utc_now_iso(),
            "level": "WARN",
            "event": event,
            "trace_id": trace_id,
            **sanitize_for_log(fields),
        }
        serialized = json.dumps(record, sort_keys=True)
        self._logger.warning(serialized)
        return serialized


logger = StructuredJsonLogger()


def compute_percentile(values: list[float], percentile: float) -> float:
    """Deterministic nearest-rank / interpolated percentile over latency samples."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (percentile / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(ordered[low], 2)
    weight = rank - low
    return round(ordered[low] * (1.0 - weight) + ordered[high] * weight, 2)
