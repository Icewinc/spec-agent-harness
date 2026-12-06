"""Stdio-only MCP server exposing the RD gate read-only resources.

The server reads versioned seeds only, never opens a network listener and
never reaches the database. Run it with ``uv run rd-gate-mcp`` (requires the
optional ``mcp`` extra).
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

from adapters.mcp.resources import (
    AVL_URI,
    CONTROLLED_DOCS_URI,
    NPI_RULES_URI,
    avl_resource,
    controlled_docs_resource,
    npi_rules_resource,
)
from adapters.mcp.tools import (
    TOOL_ARGUMENT_FIELDS,
    argument_error,
    harness_check,
    harness_pack_review,
    harness_scout,
    lookup_errata_by_code,
    search_controlled_docs,
    verify_dvt_and_bom,
)

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

_MCP_INSTALL_HINT = (
    "MCP support requires the optional 'mcp' extra; install it with: "
    "uv sync --extra mcp"
)
SERVER_NAME = "rd-gate-context"


def _load_server_class() -> type[MCPServer[Any]]:
    try:
        from mcp.server.mcpserver import MCPServer as ServerClass
    except ImportError as exc:
        raise RuntimeError(_MCP_INSTALL_HINT) from exc
    return ServerClass


def _install_argument_guard(server: MCPServer[Any]) -> None:
    """Reject raw MCP arguments outside each tool's allowed field set.

    The SDK's signature-derived model ignores unknown kwargs, so a request
    carrying ``sql`` or ``command`` would otherwise be filtered away and run
    successfully. Validate the raw request arguments before dispatch instead.

    The guard relies on a few private SDK details (``_tool_manager`` and the
    instance ``call_tool`` method). Any failure here is non-fatal: the server
    still starts, and the normal signature validation remains in place.
    """
    try:
        from mcp.types import CallToolResult, TextContent

        original_call = server.call_tool

        async def guarded_call(
            name: str,
            arguments: dict[str, Any],
            context: Any = None,
        ) -> Any:
            allowed = TOOL_ARGUMENT_FIELDS.get(name)
            if allowed is not None:
                unknown = sorted(set(arguments) - allowed)
                if unknown:
                    return CallToolResult(
                        content=[
                            TextContent(
                                type="text",
                                text=json.dumps(argument_error(name, unknown)),
                            )
                        ],
                        isError=True,
                    )
            return await original_call(name, arguments, context)

        server.call_tool = guarded_call  # type: ignore[method-assign]

        manager = getattr(server, "_tool_manager", None)
        if manager is not None:
            for tool_name in TOOL_ARGUMENT_FIELDS:
                tool = manager.get_tool(tool_name)
                if tool is not None:
                    tool.parameters["additionalProperties"] = False
    except Exception as exc:  # noqa: BLE001 - SDK internals must not block startup
        print(
            "Warning: MCP argument guard unavailable; falling back to SDK "
            f"signature validation ({exc}).",
            file=sys.stderr,
        )


def build_server() -> MCPServer[Any]:
    """Create a fresh stdio MCP server with the three read-only resources."""
    server_class = _load_server_class()
    server: MCPServer[Any] = server_class(
        SERVER_NAME,
        version="1.3.0",
        instructions=(
            "Read-only RD gate context: active controlled documents, NPI rule "
            "metadata, and the Approved Vendor List (AVL) plus Pin-to-Pin part "
            "parameter snapshot."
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
        description="Approved Vendor List (AVL) and part parameter snapshot (seed).",
        mime_type="application/json",
    )(avl_resource)
    server.tool(
        name="search_controlled_docs",
        description=(
            "Search active controlled documents for one component revision and "
            "return page-anchored hits."
        ),
    )(search_controlled_docs)
    server.tool(
        name="lookup_errata_by_code",
        description=("Find active errata whose section reference names a given code."),
    )(lookup_errata_by_code)
    server.tool(
        name="verify_dvt_and_bom",
        description=(
            "Run deterministic DVT, BOM and Pin-to-Pin rules plus the tri-state "
            "gate; no model or database is used."
        ),
    )(verify_dvt_and_bom)
    server.tool(
        name="harness_check",
        description=(
            "Check scope and run only the gate_commands declared in a TASK-SPEC."
        ),
    )(harness_check)
    server.tool(
        name="harness_scout",
        description=(
            "Build a context pack for the TASK-SPEC allowed files inside the repo."
        ),
    )(harness_scout)
    server.tool(
        name="harness_pack_review",
        description=("Build the sandwich review pack for an existing green gate run."),
    )(harness_pack_review)
    _install_argument_guard(server)
    return server


def main() -> None:
    """Run the server over stdio; no TCP port is opened."""
    try:
        server = build_server()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
