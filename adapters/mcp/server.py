"""Stdio-only MCP server exposing the RD gate read-only resources.

The server reads versioned seeds only, never opens a network listener and
never reaches the database. Run it with ``python -m adapters.mcp.server``.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from adapters.mcp.resources import (
    AVL_URI,
    CONTROLLED_DOCS_URI,
    NPI_RULES_URI,
    avl_resource,
    controlled_docs_resource,
    npi_rules_resource,
)

SERVER_NAME = "rd-gate-context"


def build_server() -> MCPServer[Any]:
    """Create a fresh stdio MCP server with the three read-only resources."""
    server: MCPServer[Any] = MCPServer(
        SERVER_NAME,
        version="1.3.0",
        instructions=(
            "Read-only RD gate context: active controlled documents, NPI rule "
            "metadata and the approved Pin-to-Pin part parameter snapshot."
        ),
    )
    server.resource(
        CONTROLLED_DOCS_URI,
        name="controlled-docs",
        description="Active controlled documents (seed snapshot).",
        mime_type="application/json",
    )(controlled_docs_resource)
    server.resource(
        NPI_RULES_URI,
        name="npi-rules",
        description="DVT and Pin-to-Pin rule metadata (seed snapshot).",
        mime_type="application/json",
    )(npi_rules_resource)
    server.resource(
        AVL_URI,
        name="avl",
        description="Approved part parameter snapshot (seed snapshot).",
        mime_type="application/json",
    )(avl_resource)
    return server


def main() -> None:
    """Run the server over stdio; no TCP port is opened."""
    build_server().run(transport="stdio")


if __name__ == "__main__":
    main()
