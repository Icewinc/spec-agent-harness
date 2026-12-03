"""Environment-backed configuration for the RD gate platform."""

from __future__ import annotations

import os

DEFAULT_DATABASE_URL = "postgresql://127.0.0.1:5432/rd_gate"


def get_database_url() -> str:
    """Return the Platform PostgreSQL URL, falling back to a local default."""
    configured = os.environ.get("RD_GATE_DATABASE_URL", "").strip()
    return configured or DEFAULT_DATABASE_URL
