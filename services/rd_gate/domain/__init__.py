"""Pure domain rules for the RD gate platform.

Every module in this package is strictly zero-IO: no file access, no
subprocess, no environment reads, no database and no network. Thresholds and
terminology are loaded by the caller and passed in as plain data structures.
"""

from __future__ import annotations

from services.rd_gate.domain.esp32_panic import PanicReport, parse_panic

__all__ = ["PanicReport", "parse_panic"]
