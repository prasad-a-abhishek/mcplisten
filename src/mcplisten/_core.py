"""
Core drain helpers for MCP SDK paginated list methods.

mcplisten is fully zero-dependency. It targets the MCP Python SDK by duck-typing:
the ``Client``, ``ClientSession``, and ``ClientSessionGroup`` classes are NOT imported
here, only inspected structurally (``hasattr`` / ``getattr``). This keeps the library
importable with just the standard library while still interoperating with the real SDK
at runtime.

Supported drain targets
-----------------------
* ``mcp.Client`` — has ``list_tools(*, cursor=..., ...)`` etc. and ``_session``.
* ``mcp.ClientSession`` — has ``list_tools(*, params=...)`` etc.
* ``mcp.ClientSessionGroup`` — exposes ``list_all_<x>`` via per-session draining.
* Anything with a matching ``list_<thing>`` async method returning an object with
  an attribute holding the items (e.g. ``tools``) and ``next_cursor``.

Concurrency safety
------------------
The MCP SDK does not support concurrent paginated requests on the same session.
mcplisten enforces a per-session async-lock so a second ``list_all_*`` call on
the same session raises ``ConcurrentCallError`` instead of corrupting state.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import uuid
from contextlib import asynccontextmanager
from typing import Any, TypeVar

__all__ = [
    "ConcurrentCallError",
    "list_all",
    "list_all_prompts",
    "list_all_prompts_sync",
    "list_all_resources",
    "list_all_resources_sync",
    "list_all_resource_templates",
    "list_all_resource_templates_sync",
    "list_all_tools",
    "list_all_tools_sync",
]

T = TypeVar("T")


class ConcurrentCallError(RuntimeError):
    """Raised when two ``list_all_*`` calls target the same session concurrently.

    The MCP Python SDK does not allow overlapping paginated requests on a single
    session; the JSON-RPC stream would interleave. Use a separate client instance
    for concurrent drains.
    """


# ----------------------------------------------------------------------
# Per-session concurrency lock table
# ----------------------------------------------------------------------

_locks: dict[int, asyncio.Lock] = {}
_locks_guard = threading.Lock()


def _get_lock(target: Any) -> asyncio.Lock:
    """Return an asyncio.Lock tied to the identity of ``target``.

    Used to serialize drain calls on the same session/client/group.
    """
    key = id(target)
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _locks[key] = lock
        return lock


# ----------------------------------------------------------------------
# Response inspection (duck-typed — works with SDK models, dicts, mocks)
# ----------------------------------------------------------------------


def _extract_cursor(response: Any) -> str | None:
    """Return the ``nextCursor`` value of an MCP list response, or ``None``.

    Supports (in priority order):
    1. ``response.next_cursor`` — MCP Python SDK Pydantic model.
    2. ``response["next_cursor"]`` or ``response["nextCursor"]`` — dict forms.
    3. ``response.nextCursor`` — camelCase attribute (some SDK builds).

    Per the MCP spec, ``nextCursor`` is either a ``string`` or ``null``. Any
    non-string non-None value (e.g. ``int``, ``bool``, ``list``, ``dict``) is
    coerced to ``None`` so the drain loop terminates instead of looping
    forever on a misbehaving server (regression: F-A1).
    """
    cur = getattr(response, "next_cursor", None)
    if cur is not None:
        return cur if isinstance(cur, str) else None
    if isinstance(response, dict):
        cur = response.get("nextCursor")
        if cur is None:
            cur = response.get("next_cursor")
        if cur is not None:
            return cur if isinstance(cur, str) else None
    cur = getattr(response, "nextCursor", None)
    return cur if isinstance(cur, str) else None


def _extract_items(response: Any, attr: str) -> list[Any]:
    """Return the items list (e.g. ``tools``) from an MCP list response.

    Tries, in order: snake_case attr → snake_case dict key → camelCase attr →
    camelCase dict key. Returns ``[]`` if no source matches.
    """
    items = getattr(response, attr, None)
    if items is None and isinstance(response, dict):
        items = response.get(attr)
    if items is None:
        camel = _to_camel(attr)
        items = getattr(response, camel, None)
    if items is None and isinstance(response, dict):
        camel = _to_camel(attr)
        items = response.get(camel)
    if items is None:
        return []
    # F-A5 fix: reject dict and str explicitly. list(dict) iterates keys,
    # list(str) splits to chars — both corrupt downstream code that expects
    # a sequence of item records. Other iterables (tuples, generators, custom
    # iterators) are still exhausted into a list via the try/except below.
    if isinstance(items, (str, dict)):
        return []
    try:
        return list(items)
    except TypeError:
        return []


def _to_camel(name: str) -> str:
    """Convert ``resource_templates`` → ``resourceTemplates``."""
    parts = name.split("_")
    return parts[0] + "".join(p.title() for p in parts[1:])


# ----------------------------------------------------------------------
# Page fetching
# ----------------------------------------------------------------------


async def _fetch_page(target: Any, method: str, cursor: str | None) -> Any:
    """Call ``target.<method>`` with the appropriate cursor kwarg.

    The MCP Python SDK has two list-method shapes:
    * ``ClientSession.list_tools(*, params=None)`` — ``params`` is ``PaginatedRequestParams(cursor=...)``.
    * ``Client.list_tools(*, cursor=..., meta=..., cache_mode=...)`` — ``cursor`` is a direct kwarg.

    mcplisten detects the signature via ``inspect.signature`` and dispatches correctly.
    """
    fn = getattr(target, method)
    sig = inspect.signature(fn)
    params = sig.parameters

    if cursor is None:
        # First page — call without cursor.
        return await fn()

    if "cursor" in params:
        # Client-style: cursor is a direct kwarg.
        return await fn(cursor=cursor)

    if "params" in params:
        # ClientSession-style: cursor goes through PaginatedRequestParams.
        # We avoid importing mcp.types at runtime (zero-dep contract), so build
        # the params object structurally — most implementations accept either a
        # dict or a PaginatedRequestParams instance.
        try:
            params_obj = _build_params(cursor)
        except Exception:
            params_obj = {"cursor": cursor}
        return await fn(params=params_obj)

    # Unknown signature — try cursor= as a last resort.
    return await fn(cursor=cursor)


def _build_params(cursor: str) -> dict[str, Any]:
    """Build the ``params=`` payload for ``ClientSession.list_<thing>(params=...)``.

    Returns a dict — the MCP SDK's Pydantic ``ListToolsRequest`` (and siblings)
    accept either a ``PaginatedRequestParams`` instance or a plain ``dict``
    matching its shape. Using a dict keeps mcplisten zero-dependency while
    interoperating with the real SDK.
    """
    return {"cursor": cursor}


# ----------------------------------------------------------------------
# Drain entrypoints (async)
# ----------------------------------------------------------------------


async def list_all_tools(client: Any) -> list[Any]:
    """Drain all pages of ``list_tools()`` from ``client`` and return every tool.

    Works with ``mcp.Client``, ``mcp.ClientSession``, and
    ``mcp.ClientSessionGroup``. Concurrent calls on the same session raise
    :class:`ConcurrentCallError`.
    """
    return await list_all(client, "list_tools", "tools")


async def list_all_resources(client: Any) -> list[Any]:
    """Drain all pages of ``list_resources()`` into a flat list."""
    return await list_all(client, "list_resources", "resources")


async def list_all_prompts(client: Any) -> list[Any]:
    """Drain all pages of ``list_prompts()`` into a flat list."""
    return await list_all(client, "list_prompts", "prompts")


async def list_all_resource_templates(client: Any) -> list[Any]:
    """Drain all pages of ``list_resource_templates()`` into a flat list."""
    return await list_all(client, "list_resource_templates", "resource_templates")


async def list_all(client: Any, method: str, items_key: str) -> list[Any]:
    """Generic drain helper.

    Parameters
    ----------
    client:
        An MCP ``Client``, ``ClientSession``, ``ClientSessionGroup``, or any
        object exposing ``<method>`` as a coroutine.
    method:
        Name of the list method (e.g. ``"list_tools"``).
    items_key:
        Attribute name on the response holding the items list (e.g. ``"tools"``).

    Returns
    -------
    list
        Flat list of all items across every page.

    Raises
    ------
    ConcurrentCallError
        If another ``list_all_*`` call is already in progress on the same session.
    AttributeError
        If ``client`` has no ``method`` attribute.
    """
    if not hasattr(client, method):
        # ClientSessionGroup is allowed even though it has no list_tools itself
        # — it's detected below via _sessions. The error is only raised if the
        # input is neither a session group nor has the expected list method.
        if not (hasattr(client, "_sessions") and isinstance(client._sessions, dict)):
            raise AttributeError(
                f"Client {type(client).__name__!r} has no method {method!r}. "
                "Pass an mcp.Client, ClientSession, ClientSessionGroup, or any object "
                "exposing the list method."
            )

    lock = _get_lock(client)
    if lock.locked():
        raise ConcurrentCallError(
            "Another list_all_* call is already in progress on this client. "
            "Use a separate client instance for concurrent drains — the MCP SDK "
            "does not support overlapping paginated requests on one session."
        )

    async with lock:
        # ClientSessionGroup — drain each connected session sequentially and
        # aggregate. Empty group → empty list (per acceptance criterion #19).
        if hasattr(client, "_sessions") and isinstance(client._sessions, dict):
            aggregated: list[Any] = []
            for session in list(client._sessions.keys()):
                aggregated.extend(await list_all(session, method, items_key))
            return aggregated

        # Single client / session path
        results: list[Any] = []
        cursor: str | None = None
        while True:
            response = await _fetch_page(client, method, cursor)
            results.extend(_extract_items(response, items_key))
            cursor = _extract_cursor(response)
            if cursor is None:
                break
        return results


# ----------------------------------------------------------------------
# Drain entrypoints (sync) — for SyncMCPClient (mcpsync) and similar
# ----------------------------------------------------------------------


def list_all_tools_sync(client: Any) -> list[Any]:
    """Synchronous wrapper around :func:`list_all_tools`.

    Drives the async drain from a fresh event loop. Intended for use with
    synchronous MCP clients (e.g. ``mcpsync.SyncMCPClient``). If called from
    inside an existing event loop, raises ``RuntimeError``.
    """
    return _run_async(list_all_tools(client))


def list_all_resources_sync(client: Any) -> list[Any]:
    """Synchronous wrapper around :func:`list_all_resources`."""
    return _run_async(list_all_resources(client))


def list_all_prompts_sync(client: Any) -> list[Any]:
    """Synchronous wrapper around :func:`list_all_prompts`."""
    return _run_async(list_all_prompts(client))


def list_all_resource_templates_sync(client: Any) -> list[Any]:
    """Synchronous wrapper around :func:`list_all_resource_templates`."""
    return _run_async(list_all_resource_templates(client))


def _run_async(coro_factory: Any) -> Any:
    """Run a coroutine to completion, even if the caller is already in a loop.

    Strategy: open a fresh thread with its own event loop so we never nest loops.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # Not in a loop — run directly.
        return asyncio.run(coro_factory)

    # Already in a loop — dispatch to a worker thread with its own loop.
    result_box: list[Any] = []
    error_box: list[BaseException] = []

    def _runner() -> None:
        new_loop = asyncio.new_event_loop()
        try:
            result_box.append(new_loop.run_until_complete(coro_factory))
        except BaseException as exc:  # noqa: BLE001 — propagate verbatim
            error_box.append(exc)
        finally:
            new_loop.close()

    thread = threading.Thread(target=_runner, daemon=True, name=f"mcplisten-{uuid.uuid4().hex[:8]}")
    thread.start()
    thread.join()
    if error_box:
        raise error_box[0]
    return result_box[0]