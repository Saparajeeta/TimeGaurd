"""Tamper-evident hash-chained audit ledger."""

from .ledger import (
    GENESIS_HASH,
    append_audit_event,
    compute_entry_hash,
    list_audit_events,
    verify_audit_chain,
)

__all__ = [
    "GENESIS_HASH",
    "append_audit_event",
    "compute_entry_hash",
    "list_audit_events",
    "verify_audit_chain",
]
