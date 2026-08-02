"""
Shared fixtures and fake MCP servers for mcplisten tests.

mcplisten is zero-dep, so we never import the real ``mcp`` SDK in tests. Instead,
every test uses one of two strategies:

1. **Fake sessions** — Python classes that mimic the duck-typed shape mcplisten
   expects (``list_tools`` returning an object with ``.tools`` + ``.next_cursor``).
2. **Real stdio MCP server** — a tiny script that runs as a subprocess and
   speaks the JSON-RPC stdio protocol. Used for CLI tests.
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass, field
from typing import Any, Callable


# ----------------------------------------------------------------------
# Fake session objects (duck-typed)
# ----------------------------------------------------------------------


@dataclass
class _Response:
    """Fake MCP list-method response — supports both attribute and dict access."""

    items_attr: str
    items: list[Any]
    next_cursor: str | None = None

    def __getattr__(self, name: str) -> Any:
        if name == self.items_attr:
            return self.items
        if name == "nextCursor":
            return self.next_cursor
        if name == "next_cursor":
            return self.next_cursor
        raise AttributeError(name)


class FakeSession:
    """A duck-typed stand-in for ``mcp.ClientSession`` / ``mcp.Client``.

    Records every call so tests can assert the cursor walk. Configure the
    server's per-page behavior via ``pages`` (list of (items, next_cursor))
    and ``method_pages`` for routing by method name.
    """

    def __init__(
        self,
        pages: list[tuple[list[Any], str | None]] | None = None,
        method_pages: dict[str, list[tuple[list[Any], str | None]]] | None = None,
        items_attr: str = "tools",
        cursor_kwarg: str = "params",
    ) -> None:
        # If method_pages is provided, route per-method; else apply ``pages`` to all.
        self._method_pages = method_pages or {}
        self._default_pages = pages or []
        self.items_attr = items_attr
        self.cursor_kwarg = cursor_kwarg
        self.calls: list[dict[str, Any]] = []
        # Track cursor walk state per method
        self._index: dict[str, int] = {}

    def _get_pages(self, method: str) -> list[tuple[list[Any], str | None]]:
        return self._method_pages.get(method, self._default_pages)

    def _bump_index(self, method: str) -> int:
        i = self._index.get(method, 0)
        self._index[method] = i + 1
        return i

    def _reset_index(self, method: str) -> None:
        """Reset the per-method page index (called when a drain terminates)."""
        self._index[method] = 0

    async def list_tools(self, **kwargs: Any) -> _Response:
        self.calls.append({"method": "list_tools", "kwargs": dict(kwargs)})
        idx = self._bump_index("list_tools")
        pages = self._get_pages("list_tools")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        if cursor is None:
            self._reset_index("list_tools")
        return _Response(self.items_attr, list(items), cursor)

    async def list_resources(self, **kwargs: Any) -> _Response:
        self.calls.append({"method": "list_resources", "kwargs": dict(kwargs)})
        idx = self._bump_index("list_resources")
        pages = self._get_pages("list_resources")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        if cursor is None:
            self._reset_index("list_resources")
        return _Response("resources", list(items), cursor)

    async def list_prompts(self, **kwargs: Any) -> _Response:
        self.calls.append({"method": "list_prompts", "kwargs": dict(kwargs)})
        idx = self._bump_index("list_prompts")
        pages = self._get_pages("list_prompts")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        if cursor is None:
            self._reset_index("list_prompts")
        return _Response("prompts", list(items), cursor)

    async def list_resource_templates(self, **kwargs: Any) -> _Response:
        self.calls.append({"method": "list_resource_templates", "kwargs": dict(kwargs)})
        idx = self._bump_index("list_resource_templates")
        pages = self._get_pages("list_resource_templates")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        if cursor is None:
            self._reset_index("list_resource_templates")
        return _Response("resource_templates", list(items), cursor)


class FakeClient:
    """Duck-typed ``mcp.Client`` — uses ``cursor=`` kwarg directly (not ``params=``)."""

    def __init__(
        self,
        pages: list[tuple[list[Any], str | None]] | None = None,
        items_attr: str = "tools",
    ) -> None:
        self._default_pages = pages or []
        self.items_attr = items_attr
        self.calls: list[dict[str, Any]] = []
        self._index: dict[str, int] = {}

    async def list_tools(self, *, cursor: str | None = None, **kwargs: Any) -> _Response:
        self.calls.append({"method": "list_tools", "cursor": cursor, "kwargs": dict(kwargs)})
        return self._respond("list_tools", "tools", cursor)

    async def list_resources(self, *, cursor: str | None = None, **kwargs: Any) -> _Response:
        self.calls.append({"method": "list_resources", "cursor": cursor, "kwargs": dict(kwargs)})
        return self._respond("list_resources", "resources", cursor)

    async def list_prompts(self, *, cursor: str | None = None, **kwargs: Any) -> _Response:
        self.calls.append({"method": "list_prompts", "cursor": cursor, "kwargs": dict(kwargs)})
        return self._respond("list_prompts", "prompts", cursor)

    async def list_resource_templates(self, *, cursor: str | None = None, **kwargs: Any) -> _Response:
        self.calls.append({"method": "list_resource_templates", "cursor": cursor, "kwargs": dict(kwargs)})
        return self._respond("list_resource_templates", "resource_templates", cursor)

    def _respond(self, method: str, attr: str, cursor: str | None) -> _Response:
        idx = self._index.get(method, 0)
        self._index[method] = idx + 1
        pages = self._default_pages
        if idx >= len(pages):
            items, next_cursor = [], None
        else:
            items, next_cursor = pages[idx]
        if next_cursor is None:
            self._index[method] = 0
        return _Response(attr, list(items), next_cursor)


class FakeSessionGroup:
    """Duck-typed ``mcp.ClientSessionGroup`` — has ``_sessions`` dict mapping to FakeSession."""

    def __init__(self, sessions: list[FakeSession] | None = None) -> None:
        self._sessions: dict[FakeSession, Any] = {s: object() for s in (sessions or [])}

    # No list_tools/etc. — mcplisten should introspect _sessions and recurse.


# ----------------------------------------------------------------------
# Dict-shaped response fixture (some MCP servers return raw dicts)
# ----------------------------------------------------------------------


class DictResponseSession:
    """Returns dict responses (nextCursor camelCase) instead of attribute access."""

    def __init__(self, pages: list[dict[str, Any]] | None = None) -> None:
        self._pages = pages or [{"tools": [], "nextCursor": None}]
        self.calls: list[dict[str, Any]] = []
        self._index = 0

    async def list_tools(self, *, cursor: str | None = None, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"cursor": cursor})
        idx = self._index
        self._index += 1
        if idx >= len(self._pages):
            return {"tools": [], "nextCursor": None}
        return self._pages[idx]


# ----------------------------------------------------------------------
# Real stdio MCP server for CLI tests
# ----------------------------------------------------------------------


PAGINATING_SERVER_PY = '''\
"""Tiny MCP stdio server used by CLI smoke tests."""

import json
import sys

ITEMS_PER_PAGE = 5
TOTAL_TOOLS = 12

def send(msg):
    sys.stdout.write(json.dumps(msg) + "\\n")
    sys.stdout.flush()

def send_error(req_id, code, message):
    send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

initialized = False
while True:
    line = sys.stdin.readline()
    if not line:
        break
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        continue
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "fake-paginating", "version": "0.0.1"},
                "capabilities": {"tools": {"listChanged": True}},
            },
        })
    elif method == "notifications/initialized":
        initialized = True
        # No response for notifications
    elif method == "tools/list":
        params = msg.get("params") or {}
        cursor = params.get("cursor")
        offset = int(cursor) if cursor else 0
        page = []
        for i in range(offset, min(offset + ITEMS_PER_PAGE, TOTAL_TOOLS)):
            page.append({"name": f"tool_{i}", "description": f"fake tool {i}"})
        next_cursor = str(offset + ITEMS_PER_PAGE) if offset + ITEMS_PER_PAGE < TOTAL_TOOLS else None
        send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": page, "nextCursor": next_cursor}})
    elif method == "resources/list":
        send({"jsonrpc": "2.0", "id": req_id, "result": {"resources": [], "nextCursor": None}})
    elif method == "prompts/list":
        send({"jsonrpc": "2.0", "id": req_id, "result": {"prompts": [], "nextCursor": None}})
    elif method == "resources/templates/list":
        send({"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": [], "nextCursor": None}})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": req_id, "result": None})
        break
    elif method == "exit":
        break
    elif req_id is not None:
        send_error(req_id, -32601, f"Method not found: {method}")
'''