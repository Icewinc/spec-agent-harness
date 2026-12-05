"""Loader for the versioned DVT threshold seed.

Reading the seed is IO, so it lives here rather than in ``domain/``; the domain
layer receives the loaded :class:`DvtLimits` as plain data.
"""

from __future__ import annotations

import json
from importlib.resources import files

from services.rd_gate.domain.dvt_rules import DvtLimits


def load_dvt_limits() -> DvtLimits:
    """Load and validate the versioned DVT threshold seed."""
    raw = (
        files("services.rd_gate.seeds")
        .joinpath("dvt_limits.json")
        .read_text(encoding="utf-8")
    )
    return DvtLimits.model_validate(json.loads(raw))
