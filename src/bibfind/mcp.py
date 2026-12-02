"""Minimal MCP stdio server (newline-delimited JSON-RPC, no dependencies).

Two coarse tools. `resolve` does the whole pipeline in one call so a small
local model has almost nothing to orchestrate and no reason to invent a field.
"""

from __future__ import annotations

import json
import sys

from . import __version__, cli

TOOLS = [
    {
        "name": "resolve",
        "description": (
            "Resolve a paper to BibTeX from Crossref, OpenAlex, DataCite, doi.org or PubMed. "
            "Returns status ok|ambiguous|not_found|error. On ok, relay entry.bibtex exactly as "
            "returned: do not edit, reorder, rename or complete any field. On ambiguous, show the "
            "candidates and ask which one. On not_found, say the paper could not be verified."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Title, author + title, DOI, arXiv:1706.03762, or PMID:12345.",
                },
                "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20},
                "verify": {"type": "boolean", "default": True},
            },
            "required": ["query"],
        },
    },
    {
        "name": "doctor",
        "description": "Probe every registry from this machine and report reachability and latency.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _call(name: str, arguments: dict) -> str:
    if name == "resolve":
        query = arguments.get("query") or arguments.get("identifier") or ""
        result = cli.resolve(
            str(query),
            verify_entry=bool(arguments.get("verify", True)),
            limit=int(arguments.get("limit", 8)),
        )
        return json.dumps(result, indent=2, ensure_ascii=False)
    if name == "doctor":
        return cli.doctor_text()
    raise ValueError(f"unknown tool: {name}")


def _handle(message: dict) -> dict | None:
    method = message.get("method")
    request_id = message.get("id")

    if method == "initialize":
        params = message.get("params") or {}
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "bibfind", "version": __version__},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        params = message.get("params") or {}
        try:
            text = _call(params.get("name", ""), params.get("arguments") or {})
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": False},
            }
        except Exception as exc:  # report, never crash the session
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": f"error: {exc}"}], "isError": True},
            }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}

    if request_id is None:
        return None  # notification

    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = _handle(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
