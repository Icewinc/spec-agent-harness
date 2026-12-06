"""Tests for the read-only MCP resource payloads and stdio server wiring."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest

# The adapter imports the optional MCP SDK; without the extra, skip cleanly
# instead of failing collection.
pytest.importorskip("mcp")

from adapters.mcp.resources import (
    AVL_URI,
    CONTROLLED_DOCS_URI,
    NPI_RULES_URI,
    avl_resource,
    controlled_docs_resource,
    npi_rules_resource,
)
from adapters.mcp.server import build_server
from services.rd_gate.domain.pin_to_pin import (
    ComponentSpec,
    evaluate_pin_to_pin,
)
from services.rd_gate.seeds.pin_to_pin import (
    load_pin_to_pin_seed,
    parse_pin_to_pin_seed,
)

_ABSOLUTE_LOCAL_PATH_RE = re.compile(r"(?:^|[\"'])/(?:Users|home|private|tmp|var|opt)/")


def test_controlled_docs_are_active_only_and_sorted() -> None:
    payload = controlled_docs_resource()
    documents: list[dict[str, Any]] = payload["documents"]

    assert payload["uri"] == CONTROLLED_DOCS_URI
    assert payload["count"] == len(documents)
    assert documents, "the seed must contain at least one active document"
    assert all(doc["effective_status"] == "active" for doc in documents)
    assert all(
        set(doc)
        == {
            "doc_id",
            "target_component",
            "doc_category",
            "rev_version",
            "effective_status",
            "source",
        }
        for doc in documents
    )
    keys = [
        (doc["target_component"], doc["doc_id"], doc["rev_version"])
        for doc in documents
    ]
    assert keys == sorted(keys)


def test_npi_rules_cover_dvt_and_pin_to_pin_and_sort_by_rule_id() -> None:
    payload = npi_rules_resource()
    rules: list[dict[str, Any]] = payload["rules"]

    assert payload["uri"] == NPI_RULES_URI
    rule_ids = [rule["rule_id"] for rule in rules]
    assert rule_ids == sorted(rule_ids)
    assert len(rule_ids) == len(set(rule_ids))
    assert "dvt.dead_time_ns" in rule_ids
    assert "pin_to_pin.package_incompatible" in rule_ids
    assert "pin_to_pin.unknown_safety_part" in rule_ids
    assert all(rule["severity"] in {"hard", "warn"} for rule in rules)
    assert all(rule["description"] for rule in rules)

    dead_time = next(rule for rule in rules if rule["rule_id"] == "dvt.dead_time_ns")
    assert dead_time["scope"] == "dvt"
    assert dead_time["severity"] == "hard"
    assert dead_time["unit"] == "ns"
    assert dead_time["thresholds"]["hard_min"] == 120.0

    pin_rule = next(
        rule for rule in rules if rule["rule_id"] == "pin_to_pin.package_incompatible"
    )
    assert pin_rule["scope"] == "pin_to_pin"
    assert pin_rule["severity"] == "hard"
    assert pin_rule["thresholds"] == {}


def test_avl_exposes_sorted_avl_and_approved_part_parameters() -> None:
    payload = avl_resource()
    parts: list[dict[str, Any]] = payload["parts"]
    avl: dict[str, Any] = payload["avl"]
    vendors: list[dict[str, Any]] = avl["vendors"]
    alternates: list[dict[str, Any]] = avl["alternates"]

    assert payload["uri"] == AVL_URI
    assert payload["kind"] == "avl_and_part_parameters"
    assert payload["rev"] == "2026.1"
    assert avl["rev"] == "2026.2"
    assert avl["source"]

    vendor_ids = [vendor["vendor_id"] for vendor in vendors]
    assert vendor_ids == sorted(vendor_ids)
    assert all(
        set(vendor) == {"vendor_id", "manufacturer", "status", "qualification_scope"}
        for vendor in vendors
    )
    assert {vendor["status"] for vendor in vendors} >= {"approved", "conditional"}

    alt_keys = [
        (item["primary_part_number"], item["alternate_part_number"])
        for item in alternates
    ]
    assert alt_keys == sorted(alt_keys)
    assert all(
        set(item)
        == {
            "primary_part_number",
            "alternate_part_number",
            "manufacturer",
            "status",
            "notes",
        }
        for item in alternates
    )
    assert {item["status"] for item in alternates} >= {
        "approved",
        "restricted",
        "disqualified",
    }

    assert len(parts) >= 14
    part_numbers = [part["part_number"] for part in parts]
    assert part_numbers == sorted(part_numbers)
    assert all(
        set(part) == {"part_number", "manufacturer", "package", "rohs", "safety"}
        for part in parts
    )
    assert any(part["rohs"] is False for part in parts)
    assert any(part["safety"] is True for part in parts)


def test_pin_to_pin_seed_validates_avl_references() -> None:
    seed = load_pin_to_pin_seed()
    assert seed.avl.rev == "2026.2"
    assert len(seed.avl.vendors) >= 2
    assert len(seed.avl.alternates) >= 4

    raw = seed.model_dump()
    raw["avl"]["alternates"][0]["alternate_part_number"] = "UNKNOWN-PART"
    with pytest.raises(ValueError, match="unknown alternate part"):
        parse_pin_to_pin_seed(json.dumps(raw))

    raw_dup_vendor = seed.model_dump()
    raw_dup_vendor["avl"]["vendors"].append(raw_dup_vendor["avl"]["vendors"][0])
    with pytest.raises(ValueError, match="duplicate vendor_id"):
        parse_pin_to_pin_seed(json.dumps(raw_dup_vendor))


def test_each_resource_is_deterministic() -> None:
    for resource in (
        controlled_docs_resource,
        npi_rules_resource,
        avl_resource,
    ):
        assert resource() == resource()


def test_resources_contain_no_local_paths_or_secrets() -> None:
    serialized = json.dumps(
        [
            controlled_docs_resource(),
            npi_rules_resource(),
            avl_resource(),
        ],
        ensure_ascii=False,
    )

    assert _ABSOLUTE_LOCAL_PATH_RE.search(serialized) is None
    lowered = serialized.lower()
    for marker in ("api_key", "apikey", "password", "secret", "token="):
        assert marker not in lowered


def test_build_server_registers_the_three_resources() -> None:
    server = build_server()

    resources = asyncio.run(server.list_resources())

    by_uri = {str(resource.uri): resource for resource in resources}
    assert set(by_uri) == {CONTROLLED_DOCS_URI, NPI_RULES_URI, AVL_URI}
    assert by_uri[CONTROLLED_DOCS_URI].name == "controlled-docs"
    assert by_uri[NPI_RULES_URI].name == "npi-rules"
    assert by_uri[AVL_URI].name == "avl"


def test_server_reads_each_resource_as_matching_json() -> None:
    server = build_server()

    for uri, resource in (
        (CONTROLLED_DOCS_URI, controlled_docs_resource),
        (NPI_RULES_URI, npi_rules_resource),
        (AVL_URI, avl_resource),
    ):
        contents = asyncio.run(server.read_resource(uri))
        assert len(contents) == 1
        assert json.loads(contents[0].content) == resource()


def _domain_pin_to_pin_severities() -> dict[str, str]:
    """Trigger every domain Pin-to-Pin rule and record its rule id/severity."""
    old = ComponentSpec(
        part_number="OLD",
        manufacturer="Acme Semi",
        package="P",
        pin_count=8,
        voltage_max_v=36.0,
        current_max_a=2.0,
        temp_min_c=-40.0,
        temp_max_c=125.0,
        rohs=True,
        safety=True,
    )
    new = ComponentSpec(
        part_number="NEW",
        manufacturer="Beta Micro",
        package="Q",
        pin_count=6,
        voltage_max_v=30.0,
        current_max_a=1.0,
        temp_min_c=-20.0,
        temp_max_c=105.0,
        rohs=False,
        safety=False,
    )
    hits = [
        *evaluate_pin_to_pin(old, new, criticality="standard"),
        *evaluate_pin_to_pin(None, new, criticality="standard"),
        *evaluate_pin_to_pin(old, None, criticality="safety"),
    ]
    return {hit.rule_id: hit.severity for hit in hits}


def test_pin_to_pin_rule_metadata_matches_domain_rules() -> None:
    payload = npi_rules_resource()
    exposed = {
        rule["rule_id"]: rule["severity"]
        for rule in payload["rules"]
        if rule["scope"] == "pin_to_pin"
    }

    assert exposed == _domain_pin_to_pin_severities()
