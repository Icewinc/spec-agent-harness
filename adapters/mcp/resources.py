"""Read-only MCP resource payloads built from versioned seeds.

The functions return plain serialisable snapshots and never mutate state. They
read only the checked-in seed files; no database, network or environment access
is involved. Every list is sorted deterministically so repeated reads are
byte-for-byte stable.
"""

from __future__ import annotations

from typing import Any, TypedDict

from services.rd_gate.seeds import load_seed_payload
from services.rd_gate.seeds.dvt import load_dvt_limits
from services.rd_gate.seeds.pin_to_pin import (
    load_pin_to_pin_library,
    load_pin_to_pin_seed,
)

CONTROLLED_DOCS_URI = "rdgate://controlled-docs"
NPI_RULES_URI = "rdgate://npi-rules"
AVL_URI = "rdgate://avl"


class RuleSnapshot(TypedDict):
    """One read-only rule metadata record."""

    rule_id: str
    scope: str
    severity: str
    unit: str | None
    description: str
    thresholds: dict[str, float]


_PIN_TO_PIN_RULES: tuple[tuple[str, str, str], ...] = (
    (
        "pin_to_pin.package_incompatible",
        "hard",
        "Replacement package must exactly match the original package.",
    ),
    (
        "pin_to_pin.pin_count_mismatch",
        "hard",
        "Replacement pin count must match the original pin count.",
    ),
    (
        "pin_to_pin.voltage_below",
        "hard",
        "Replacement maximum voltage must not be below the original rating.",
    ),
    (
        "pin_to_pin.temp_range_narrower",
        "hard",
        "Replacement temperature range must cover the original range.",
    ),
    (
        "pin_to_pin.current_below",
        "hard",
        "Replacement maximum current must not be below the original rating.",
    ),
    (
        "pin_to_pin.rohs_lost",
        "hard",
        "A RoHS-compliant part must not be replaced by a non-compliant part.",
    ),
    (
        "pin_to_pin.safety_lost",
        "hard",
        "A safety-qualified or safety-critical part must stay safety qualified.",
    ),
    (
        "pin_to_pin.unknown_part",
        "warn",
        "A part missing from the Pin-to-Pin library requires manual review.",
    ),
    (
        "pin_to_pin.unknown_safety_part",
        "hard",
        "A safety-critical substitution missing from the library is blocked.",
    ),
)


def controlled_docs_resource() -> dict[str, Any]:
    """Active controlled-document metadata sorted by component/doc/revision."""
    seeds = load_seed_payload()
    documents = sorted(
        (doc for doc in seeds.docs if doc.effective_status == "active"),
        key=lambda doc: (doc.target_component, doc.doc_id, doc.rev_version),
    )
    return {
        "uri": CONTROLLED_DOCS_URI,
        "count": len(documents),
        "documents": [
            {
                "doc_id": doc.doc_id,
                "target_component": doc.target_component,
                "doc_category": doc.doc_category,
                "rev_version": doc.rev_version,
                "effective_status": doc.effective_status,
                "source": doc.source_url,
            }
            for doc in documents
        ],
    }


def _dvt_rule_snapshots() -> list[RuleSnapshot]:
    limits = load_dvt_limits()
    rules: list[RuleSnapshot] = []
    for name, rule in limits.limits.items():
        thresholds: dict[str, float] = {}
        if rule.target is not None:
            thresholds["target"] = rule.target
        if rule.hard_tolerance is not None:
            thresholds["hard_tolerance"] = rule.hard_tolerance
        if rule.warn_tolerance is not None:
            thresholds["warn_tolerance"] = rule.warn_tolerance
        if rule.hard_min is not None:
            thresholds["hard_min"] = rule.hard_min
        if rule.hard_max is not None:
            thresholds["hard_max"] = rule.hard_max
        if rule.warn_min is not None:
            thresholds["warn_min"] = rule.warn_min
        if rule.warn_max is not None:
            thresholds["warn_max"] = rule.warn_max
        has_hard_threshold = (
            rule.hard_tolerance is not None
            or rule.hard_min is not None
            or rule.hard_max is not None
        )
        rules.append(
            {
                "rule_id": f"dvt.{name}",
                "scope": "dvt",
                "severity": "hard" if has_hard_threshold else "warn",
                "unit": rule.unit or None,
                "description": rule.description,
                "thresholds": thresholds,
            }
        )
    return rules


def _pin_to_pin_rule_snapshots() -> list[RuleSnapshot]:
    return [
        {
            "rule_id": rule_id,
            "scope": "pin_to_pin",
            "severity": severity,
            "unit": None,
            "description": description,
            "thresholds": {},
        }
        for rule_id, severity, description in _PIN_TO_PIN_RULES
    ]


def npi_rules_resource() -> dict[str, Any]:
    """DVT and Pin-to-Pin rule metadata sorted by rule id."""
    limits = load_dvt_limits()
    library = load_pin_to_pin_library()
    rules = _dvt_rule_snapshots() + _pin_to_pin_rule_snapshots()
    rules.sort(key=lambda rule: rule["rule_id"])
    return {
        "uri": NPI_RULES_URI,
        "sources": {
            "dvt_spec_rev": limits.spec_rev,
            "pin_to_pin_rev": library.rev,
        },
        "rules": rules,
    }


def avl_resource() -> dict[str, Any]:
    """Approved Vendor List (AVL) and approved-part parameter snapshot."""
    seed = load_pin_to_pin_seed()
    parts = sorted(seed.parts.values(), key=lambda part: part.part_number)
    vendors = sorted(seed.avl.vendors, key=lambda vendor: vendor.vendor_id)
    alternates = sorted(
        seed.avl.alternates,
        key=lambda item: (item.primary_part_number, item.alternate_part_number),
    )
    return {
        "uri": AVL_URI,
        "rev": seed.rev,
        "source": seed.source,
        "kind": "avl_and_part_parameters",
        "avl": {
            "rev": seed.avl.rev,
            "source": seed.avl.source,
            "vendors": [vendor.model_dump() for vendor in vendors],
            "alternates": [item.model_dump() for item in alternates],
        },
        "parts": [
            {
                "part_number": part.part_number,
                "manufacturer": part.manufacturer,
                "package": part.package,
                "rohs": part.rohs,
                "safety": part.safety,
            }
            for part in parts
        ],
    }
