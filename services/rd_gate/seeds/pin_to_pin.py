"""Loader for the versioned Pin-to-Pin component parameter library.

Reading the seed is IO, so it lives here rather than in ``domain/``; the domain
layer receives the validated :class:`PinToPinLibrary` as plain data.
"""

from __future__ import annotations

import json
from importlib.resources import files

from services.rd_gate.domain.pin_to_pin import PinToPinLibrary


def parse_pin_to_pin_library(raw_text: str) -> PinToPinLibrary:
    """Validate a JSON string as a Pin-to-Pin library."""
    return PinToPinLibrary.model_validate(json.loads(raw_text))


def load_pin_to_pin_library() -> PinToPinLibrary:
    """Load and validate the versioned Pin-to-Pin seed shipped with the service."""
    raw = (
        files("services.rd_gate.seeds")
        .joinpath("pin_to_pin.json")
        .read_text(encoding="utf-8")
    )
    return parse_pin_to_pin_library(raw)
