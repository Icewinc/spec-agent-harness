"""FastAPI service layer for the RD gate platform."""

from __future__ import annotations

from services.rd_gate.api.app import app, build_app

__all__ = ["app", "build_app"]
