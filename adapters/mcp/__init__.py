"""MCP adapter exports.

Importing this package only wires resources and tool callables; using
``build_server()`` or ``main()`` requires the optional ``mcp`` extra
(``uv sync --extra mcp``).
"""

from __future__ import annotations

from adapters.mcp.resources import (
    AVL_URI,
    CONTROLLED_DOCS_URI,
    NPI_RULES_URI,
    avl_resource,
    controlled_docs_resource,
    npi_rules_resource,
)
from adapters.mcp.server import SERVER_NAME, build_server, main
from adapters.mcp.tools import (
    harness_check,
    harness_pack_review,
    harness_scout,
    lookup_errata_by_code,
    search_controlled_docs,
    verify_dvt_and_bom,
)

__all__ = [
    "AVL_URI",
    "CONTROLLED_DOCS_URI",
    "NPI_RULES_URI",
    "SERVER_NAME",
    "avl_resource",
    "build_server",
    "controlled_docs_resource",
    "harness_check",
    "harness_pack_review",
    "harness_scout",
    "lookup_errata_by_code",
    "main",
    "npi_rules_resource",
    "search_controlled_docs",
    "verify_dvt_and_bom",
]
