"""Versioned bilingual terminology for deterministic keyword expansion.

The hash embedding carries no semantics, so a Chinese query cannot reach an
English chunk by vector similarity alone. Rather than adding a translation
model, the keyword channel expands queries through this small versioned table,
keeping cross-language recall deterministic and offline.
"""

from __future__ import annotations

import json
from importlib.resources import files

from pydantic import BaseModel, Field, model_validator


class TerminologyEntry(BaseModel):
    """A single English/Chinese term pair."""

    english: str = Field(min_length=1)
    chinese: str = Field(min_length=1)


class Terminology(BaseModel):
    """A versioned set of bilingual terms used for keyword expansion."""

    version: str = Field(min_length=1)
    entries: list[TerminologyEntry]

    @model_validator(mode="after")
    def _check_entries(self) -> Terminology:
        if not self.entries:
            raise ValueError("terminology must contain at least one entry")
        english = [entry.english for entry in self.entries]
        if len(set(english)) != len(english):
            raise ValueError("duplicate english term in terminology")
        chinese = [entry.chinese for entry in self.entries]
        if len(set(chinese)) != len(chinese):
            raise ValueError("duplicate chinese term in terminology")
        return self

    def expand(self, text: str) -> tuple[str, ...]:
        """Return every term in ``text`` plus its counterpart in the other language.

        Expansion is deterministic and order-stable so search results do not
        depend on dictionary iteration order.
        """
        normalised = text.lower()
        found: list[str] = []
        for entry in self.entries:
            english = entry.english.lower()
            chinese = entry.chinese
            if english in normalised or chinese in text:
                found.extend((english, chinese))
        return tuple(dict.fromkeys(found))


def load_terminology() -> Terminology:
    """Load and validate the versioned terminology table shipped with the platform."""
    raw = (
        files("services.rd_gate.seeds")
        .joinpath("terminology.json")
        .read_text(encoding="utf-8")
    )
    return Terminology.model_validate(json.loads(raw))
