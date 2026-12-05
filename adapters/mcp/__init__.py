"""MCP adapter exports; importing this package requires the ``mcp`` extra."""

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

__all__ = [
    "AVL_URI",
    "CONTROLLED_DOCS_URI",
    "NPI_RULES_URI",
    "SERVER_NAME",
    "avl_resource",
    "build_server",
    "controlled_docs_resource",
    "main",
    "npi_rules_resource",
]
