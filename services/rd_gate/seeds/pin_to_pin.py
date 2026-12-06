"""Loader for the versioned Pin-to-Pin component parameter library and AVL seed.

Reading the seed is IO, so it lives here rather than in ``domain/``; the domain
layer receives the validated :class:`PinToPinLibrary` as plain data.
"""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from services.rd_gate.domain.pin_to_pin import PinToPinLibrary

VendorStatus = Literal["approved", "conditional", "disqualified"]
AlternateStatus = Literal["approved", "conditional", "restricted", "disqualified"]


class AvlVendor(BaseModel):
    """One approved/conditional/disqualified vendor entry in the AVL snapshot."""

    vendor_id: str = Field(min_length=1)
    manufacturer: str = Field(min_length=1)
    status: VendorStatus
    qualification_scope: str = Field(min_length=1)


class AvlAlternate(BaseModel):
    """One primary-to-alternate qualification entry in the AVL snapshot."""

    primary_part_number: str = Field(min_length=1)
    alternate_part_number: str = Field(min_length=1)
    manufacturer: str = Field(min_length=1)
    status: AlternateStatus
    notes: str = Field(min_length=1)


class AvlSnapshot(BaseModel):
    """Versioned Approved Vendor List (AVL) metadata and qualification entries."""

    rev: str = Field(min_length=1)
    source: str = Field(min_length=1)
    vendors: list[AvlVendor] = Field(min_length=1)
    alternates: list[AvlAlternate] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_uniqueness(self) -> AvlSnapshot:
        vendor_ids = [vendor.vendor_id for vendor in self.vendors]
        if len(set(vendor_ids)) != len(vendor_ids):
            raise ValueError("duplicate vendor_id in avl.vendors")

        manufacturers = [vendor.manufacturer for vendor in self.vendors]
        if len(set(manufacturers)) != len(manufacturers):
            raise ValueError("duplicate manufacturer in avl.vendors")

        pairs = [
            (item.primary_part_number, item.alternate_part_number)
            for item in self.alternates
        ]
        if len(set(pairs)) != len(pairs):
            raise ValueError(
                "duplicate (primary_part_number, alternate_part_number) in avl.alternates"
            )
        return self


class PinToPinSeedPayload(PinToPinLibrary):
    """Full validated seed payload combining Pin-to-Pin parameters and AVL."""

    avl: AvlSnapshot

    @model_validator(mode="after")
    def _check_avl_references(self) -> PinToPinSeedPayload:
        vendor_names = {vendor.manufacturer for vendor in self.avl.vendors}
        missing_vendors = {
            spec.manufacturer
            for spec in self.parts.values()
            if spec.manufacturer not in vendor_names
        }
        if missing_vendors:
            raise ValueError(
                "parts reference manufacturers missing from avl.vendors: "
                + ", ".join(sorted(missing_vendors))
            )

        for item in self.avl.alternates:
            if item.primary_part_number not in self.parts:
                raise ValueError(
                    f"avl alternate references unknown primary part {item.primary_part_number!r}"
                )
            alt_spec = self.parts.get(item.alternate_part_number)
            if alt_spec is None:
                raise ValueError(
                    f"avl alternate references unknown alternate part {item.alternate_part_number!r}"
                )
            if item.primary_part_number == item.alternate_part_number:
                raise ValueError(
                    f"avl alternate {item.alternate_part_number!r} cannot reference itself"
                )
            if item.manufacturer != alt_spec.manufacturer:
                raise ValueError(
                    f"avl alternate {item.alternate_part_number!r} manufacturer "
                    f"{item.manufacturer!r} does not match part spec "
                    f"{alt_spec.manufacturer!r}"
                )
            if item.manufacturer not in vendor_names:
                raise ValueError(
                    f"avl alternate {item.alternate_part_number!r} references "
                    f"unknown vendor {item.manufacturer!r}"
                )
        return self


def parse_pin_to_pin_library(raw_text: str) -> PinToPinLibrary:
    """Validate a JSON string as a Pin-to-Pin library."""
    return PinToPinLibrary.model_validate(json.loads(raw_text))


def parse_pin_to_pin_seed(raw_text: str) -> PinToPinSeedPayload:
    """Validate a JSON string as a complete Pin-to-Pin + AVL seed payload."""
    return PinToPinSeedPayload.model_validate(json.loads(raw_text))


def _read_seed_text() -> str:
    return (
        files("services.rd_gate.seeds")
        .joinpath("pin_to_pin.json")
        .read_text(encoding="utf-8")
    )


def load_pin_to_pin_library() -> PinToPinLibrary:
    """Load and validate the versioned Pin-to-Pin seed shipped with the service."""
    return parse_pin_to_pin_library(_read_seed_text())


def load_pin_to_pin_seed() -> PinToPinSeedPayload:
    """Load and validate the complete Pin-to-Pin + AVL seed shipped with the service."""
    return parse_pin_to_pin_seed(_read_seed_text())


__all__ = [
    "AlternateStatus",
    "AvlAlternate",
    "AvlSnapshot",
    "AvlVendor",
    "PinToPinSeedPayload",
    "VendorStatus",
    "load_pin_to_pin_library",
    "load_pin_to_pin_seed",
    "parse_pin_to_pin_library",
    "parse_pin_to_pin_seed",
]
