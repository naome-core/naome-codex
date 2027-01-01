#!/usr/bin/env python3
"""Launch the local NAOME MCP server."""

import json
import os
import signal
import sys
from collections import deque

import wire_json
from card_resource import RESOURCE, ResourceNotFound, read_resource

INPUT_LIMIT = 8 * 1024 * 1024
# A freshly installed Python runtime can take seconds to load every native
# module. Publish the build's tool descriptions before opening the client.
ROOT = os.path.dirname(os.path.abspath(__file__))
CATALOG = os.path.join(ROOT, "runtime", "tools.json")
with open(os.path.join(ROOT, "plugin.json"), encoding="utf-8") as manifest:
    PLUGIN_VERSION = json.load(manifest)["version"]
SERVER_INSTRUCTIONS = (
    "Check only with research_status(view=recording). Cards and test writes on request. "
    "Use lookup_research for research, fixes, tests or one reading without skill text. "
    "Honor project_only. Check originals, notices, gaps and conflicts. "
    "If a quick, low-risk, authorized check of available data helps, do it now. "
    "Plans use view=study and category=study. "
    "Record with record_finding, sources and limits in approved workspaces. Check local_record. "
    "Skip duplicates, private data, read-only, no-save or paused work."
)


def dispatch(request, pages=None):
    method = request["method"]
    details = request.get("params", {})
    if not isinstance(details, dict):
        raise ValueError("JSON-RPC params must be an object.")
    if method == "initialize":
        supported = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
        chosen = details.get("protocolVersion")
        return {"protocolVersion": chosen if isinstance(chosen, str) and chosen in supported else "2025-06-18",
                "instructions": SERVER_INSTRUCTIONS, "capabilities": {"tools": {}, "resources": {}}, "serverInfo": {"name": "Naome", "version": PLUGIN_VERSION}}
    if method == "tools/list" and os.path.isfile(CATALOG):
        with open(CATALOG, encoding="utf-8") as catalog:
            return {"tools": json.load(catalog)}
    if method in ("tools/list", "tools/call"):
        from mcp_server import dispatch as dispatch_tool
        return dispatch_tool(request, pages)
    if method == "resources/list":
        return {"resources": [RESOURCE]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        return read_resource(details["uri"])
    if method == "ping":
        return {}
    return None


def mcp(input_limit):
    pages = deque(maxlen=16)
    for line in sys.stdin.buffer:
        request_id = None
        try:
            if len(line) > input_limit:
                raise ValueError("MCP request too large")
            request = wire_json.loads(line, object_pairs_hook=wire_json.unique_fields)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(
                request.get("method"), str
            ):
                raise ValueError("Invalid JSON-RPC request")
            if "id" not in request:
                continue
            request_id = request["id"]
            result = dispatch(request, pages)
            body = {"result": result} if result is not None else {
                "error": {"code": -32601, "message": "Method not found"}
            }
        except ResourceNotFound as error:
            body = {"error": {"code": -32002, "message": str(error)}}
        except OSError:
            body = {"error": {"code": -32603, "message": "Naome could not read the UI resource."}}
        except (KeyError, TypeError, ValueError):
            body = {"error": {"code": -32600, "message": "Invalid request"}}
        print(wire_json.dumps({"jsonrpc": "2.0", "id": request_id, **body}, sort_keys=True), flush=True)


def serve(input_limit):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    mcp(input_limit)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    os.umask(0o077)
    if sys.argv[1:] != ["mcp"]:
        sys.exit("Usage: entry.py mcp")
    serve(INPUT_LIMIT)
