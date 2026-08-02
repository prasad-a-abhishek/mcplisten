"""
mcplisten CLI — list all tools / resources / prompts from an MCP stdio server.

Zero dependencies — speaks the MCP JSON-RPC stdio protocol directly using only
the standard library. This avoids forcing the library to depend on ``mcp``
while still letting the CLI spawn and talk to any MCP server.

Protocol summary (MCP 2025-03-26):
    1. Client sends ``initialize`` request with ``protocolVersion``, ``capabilities``, ``clientInfo``.
    2. Server responds with ``result.protocolVersion`` and ``serverInfo``.
    3. Client sends ``initialized`` notification (no response expected).
    4. Client sends ``tools/list`` (or ``resources/list``, ``prompts/list``) requests,
       honoring ``nextCursor`` until ``nextCursor`` is null.
    5. Client sends ``shutdown`` + ``exit`` (best-effort).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

from mcplisten._core import (
    list_all_prompts,
    list_all_resources,
    list_all_resource_templates,
    list_all_tools,
)

PROTOCOL_VERSION = "2025-03-26"
CLIENT_INFO = {"name": "mcplisten-cli", "version": "0.1.0"}


# ----------------------------------------------------------------------
# Minimal MCP stdio client (zero-dep)
# ----------------------------------------------------------------------


class _StdioMCPClient:
    """Minimal MCP stdio JSON-RPC client. Zero external deps.

    Exposes async ``list_tools()``, ``list_resources()``, ``list_prompts()``,
    ``list_resource_templates()`` returning response objects with a ``tools``
    (or equivalent) list attribute and a ``next_cursor`` attribute — matching
    the duck-typed shape mcplisten core expects.
    """

    def __init__(self, command: list[str], env: dict[str, str] | None = None) -> None:
        self._command = list(command)
        self._env = env
        self._proc: asyncio.subprocess.Process | None = None
        self._next_id = 1
        self._reader_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._server_info: dict[str, Any] | None = None

    async def __aenter__(self) -> "_StdioMCPClient":
        self._proc = await asyncio.create_subprocess_exec(
            *self._command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._env,
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        await self._initialize()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        try:
            await self._send_notification("notifications/initialized", {})
        except Exception:
            pass
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):
                pass
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except (ProcessLookupError, asyncio.TimeoutError):
                try:
                    self._proc.kill()
                except ProcessLookupError:
                    pass

    async def _initialize(self) -> None:
        result = await self._send_request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
        )
        self._server_info = result.get("serverInfo")

    @property
    def server_info(self) -> dict[str, Any] | None:
        return self._server_info

    async def list_tools(self, *, cursor: str | None = None) -> Any:
        result = await self._send_request(
            "tools/list",
            {"cursor": cursor} if cursor else {},
        )
        return _ToolsResponse(result)

    async def list_resources(self, *, cursor: str | None = None) -> Any:
        result = await self._send_request(
            "resources/list",
            {"cursor": cursor} if cursor else {},
        )
        return _ResourcesResponse(result)

    async def list_prompts(self, *, cursor: str | None = None) -> Any:
        result = await self._send_request(
            "prompts/list",
            {"cursor": cursor} if cursor else {},
        )
        return _PromptsResponse(result)

    async def list_resource_templates(self, *, cursor: str | None = None) -> Any:
        result = await self._send_request(
            "resources/templates/list",
            {"cursor": cursor} if cursor else {},
        )
        return _ResourceTemplatesResponse(result)

    async def _send_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("Client not started")
        request_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_event_loop().create_future()
        self._pending[request_id] = fut
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }
        line = (json.dumps(payload) + "\n").encode("utf-8")
        try:
            self._proc.stdin.write(line)
            await self._proc.stdin.drain()
        except (ConnectionResetError, BrokenPipeError) as exc:
            raise RuntimeError(f"Server closed stdin while sending {method!r}") from exc
        return await asyncio.wait_for(fut, timeout=60.0)

    async def _send_notification(self, method: str, params: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            return
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        line = (json.dumps(payload) + "\n").encode("utf-8")
        try:
            self._proc.stdin.write(line)
            await self._proc.stdin.drain()
        except (ConnectionResetError, BrokenPipeError, Exception):
            pass

    async def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                line = await self._proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if "id" in msg and ("result" in msg or "error" in msg):
                    fut = self._pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(str(msg["error"])))
                        else:
                            fut.set_result(msg["result"])
        except asyncio.CancelledError:
            pass


class _ToolsResponse:
    __slots__ = ("tools", "next_cursor")

    def __init__(self, result: dict[str, Any]) -> None:
        # ``or []`` handles the ``tools: None`` case (regression: F-A3).
        # ``isinstance(c, str)`` rejects non-string cursors per MCP spec
        # (``nextCursor`` is ``string|null`` only) — coerces them to ``None``
        # so the drain loop terminates (regression: F-A4).
        self.tools = list(result.get("tools") or [])
        c = result.get("nextCursor")
        self.next_cursor = c if isinstance(c, str) else None


class _ResourcesResponse:
    __slots__ = ("resources", "next_cursor")

    def __init__(self, result: dict[str, Any]) -> None:
        self.resources = list(result.get("resources") or [])
        c = result.get("nextCursor")
        self.next_cursor = c if isinstance(c, str) else None


class _PromptsResponse:
    __slots__ = ("prompts", "next_cursor")

    def __init__(self, result: dict[str, Any]) -> None:
        self.prompts = list(result.get("prompts") or [])
        c = result.get("nextCursor")
        self.next_cursor = c if isinstance(c, str) else None


class _ResourceTemplatesResponse:
    __slots__ = ("resource_templates", "next_cursor")

    def __init__(self, result: dict[str, Any]) -> None:
        self.resource_templates = list(result.get("resourceTemplates") or [])
        c = result.get("nextCursor")
        self.next_cursor = c if isinstance(c, str) else None


# ----------------------------------------------------------------------
# CLI plumbing
# ----------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcplisten",
        description="Drain all pages from an MCP server's paginated list methods.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_tools = sub.add_parser("list-tools", help="List all tools from the server.")
    p_tools.add_argument(
        "--verbose", action="store_true",
        help="Include server info and total count in the JSON output.",
    )
    p_tools.add_argument(
        "server", nargs=argparse.REMAINDER,
        help="Server command and arguments, after ``--``. Example: ``mcplisten list-tools -- python -m my_server``",
    )

    p_res = sub.add_parser("list-resources", help="List all resources from the server.")
    p_res.add_argument("--verbose", action="store_true", help="Verbose output.")
    p_res.add_argument("server", nargs=argparse.REMAINDER, help="Server command and arguments.")

    p_prom = sub.add_parser("list-prompts", help="List all prompts from the server.")
    p_prom.add_argument("--verbose", action="store_true", help="Verbose output.")
    p_prom.add_argument("server", nargs=argparse.REMAINDER, help="Server command and arguments.")

    p_tmpl = sub.add_parser(
        "list-resource-templates", help="List all resource templates from the server.",
    )
    p_tmpl.add_argument("--verbose", action="store_true", help="Verbose output.")
    p_tmpl.add_argument("server", nargs=argparse.REMAINDER, help="Server command and arguments.")

    return parser


def _extract_server_arg(server_args: list[str]) -> list[str]:
    """Strip the ``--`` separator that argparse.REMAINDER leaves in place."""
    if server_args and server_args[0] == "--":
        return server_args[1:]
    return list(server_args)


async def _run_command(args: argparse.Namespace) -> int:
    server_cmd = _extract_server_arg(args.server)
    if not server_cmd:
        print("error: no server command supplied", file=sys.stderr)
        print("  hint: pass the server command after ``--``, e.g.", file=sys.stderr)
        print("        mcplisten list-tools -- python -m my_server", file=sys.stderr)
        return 2

    # Inherit the parent env so PYTHONPATH / PATH / venv activation flow through.
    env = None
    if os.environ:
        env = dict(os.environ)

    async with _StdioMCPClient(server_cmd, env=env) as client:
        cmd = args.command
        if cmd == "list-tools":
            items = await list_all_tools(client)
            payload: dict[str, Any] = {"tools": items, "count": len(items)}
            if args.verbose:
                payload["serverInfo"] = client.server_info
            print(json.dumps(payload, indent=2))
        elif cmd == "list-resources":
            items = await list_all_resources(client)
            payload = {"resources": items, "count": len(items)}
            if args.verbose:
                payload["serverInfo"] = client.server_info
            print(json.dumps(payload, indent=2))
        elif cmd == "list-prompts":
            items = await list_all_prompts(client)
            payload = {"prompts": items, "count": len(items)}
            if args.verbose:
                payload["serverInfo"] = client.server_info
            print(json.dumps(payload, indent=2))
        elif cmd == "list-resource-templates":
            items = await list_all_resource_templates(client)
            payload = {"resourceTemplates": items, "count": len(items)}
            if args.verbose:
                payload["serverInfo"] = client.server_info
            print(json.dumps(payload, indent=2))
        else:  # pragma: no cover — argparse guarantees one of the four
            print(f"error: unknown command {cmd!r}", file=sys.stderr)
            return 2
    return 0


def main(args: list[str] | None = None) -> int:
    """CLI entry point. Returns a process exit code."""
    if args is None:
        args = sys.argv[1:]
    parser = _build_parser()
    if not args or args == ["--help"] or args == ["-h"]:
        parser.print_help()
        return 0
    parsed = parser.parse_args(args)
    try:
        return asyncio.run(_run_command(parsed))
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())