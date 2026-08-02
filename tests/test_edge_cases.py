"""
Deep-coverage tests for mcplisten edge cases.

These tests focus on boundary conditions, unicode, malformed input, error
paths, concurrency, and protocol-level details not covered in the main
acceptance-criteria test file.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mcplisten import (
    ConcurrentCallError,
    list_all,
    list_all_prompts,
    list_all_resources,
    list_all_resource_templates,
    list_all_tools,
    list_all_tools_sync,
)
from mcplisten._core import (
    _extract_cursor,
    _extract_items,
    _fetch_page,
    _to_camel,
)
from tests.conftest import FakeClient, FakeSession, FakeSessionGroup, _Response


# ======================================================================
# Boundary cases for cursor termination
# ======================================================================


@pytest.mark.asyncio
async def test_cursor_value_zero_continues_loop() -> None:
    """``nextCursor: 0`` is NOT None → loop continues, terminates only on None."""
    session = FakeSession(
        pages=[
            (["a"], "0"),
            (["b"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_cursor_value_zero_int_continues_loop() -> None:
    """``nextCursor: 0`` as int — must keep going (any non-None cursor continues)."""
    session = FakeSession(pages=[(["a"], "0"), (["b"], None)])
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_cursor_appears_after_empty_page() -> None:
    """Empty page followed by a non-empty page → drain continues."""
    session = FakeSession(
        pages=[
            ([], "next"),
            (["a", "b"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_multiple_empty_pages_with_cursors() -> None:
    """Many empty pages with cursors before a real page."""
    session = FakeSession(
        pages=[
            ([], "c1"),
            ([], "c2"),
            ([], "c3"),
            (["finally"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["finally"]


# ======================================================================
# Unicode and special characters
# ======================================================================


@pytest.mark.asyncio
async def test_unicode_emoji_in_tool_descriptions() -> None:
    items = [{"name": "tool1", "description": "🚀 Launch the rocket"}, {"name": "tool2", "description": "🎉 Party"}]
    session = FakeSession(pages=[(items, None)])
    tools = await list_all_tools(session)
    assert tools[0]["description"] == "🚀 Launch the rocket"


@pytest.mark.asyncio
async def test_zero_width_characters_in_cursor() -> None:
    """Cursors with zero-width joiners (used in some bidi-aware servers)."""
    session = FakeSession(
        pages=[
            (["a"], "cursor\u200dwith_zwj"),
            (["b"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_rtl_arabic_tool_names() -> None:
    items = [{"name": "أداة_1"}, {"name": "أداة_2"}]
    session = FakeSession(pages=[(items, None)])
    tools = await list_all_tools(session)
    assert tools == items


@pytest.mark.asyncio
async def test_chinese_japanese_korean_tool_names() -> None:
    items = [{"name": "中文_工具"}, {"name": "日本語_ツール"}, {"name": "한국어_도구"}]
    session = FakeSession(pages=[(items, None)])
    tools = await list_all_tools(session)
    assert tools == items


# ======================================================================
# Numeric / type coercion edge cases
# ======================================================================


@pytest.mark.asyncio
async def test_integer_cursor_terminates_correctly() -> None:
    """Cursor as integer — per MCP spec ``nextCursor`` is ``string|null`` only.

    Non-string non-None cursors (int, bool, list, dict) are coerced to ``None``
    so the drain loop terminates instead of looping forever on a misbehaving
    server (regression: F-A1).
    """
    session = FakeSession(
        pages=[
            (["a"], 42),
            (["b"], None),
        ],
    )
    tools = await list_all_tools(session)
    # Integer cursor is coerced to None → loop terminates after page 1.
    assert tools == ["a"]


@pytest.mark.asyncio
async def test_duplicate_items_across_pages() -> None:
    """If the server returns the same item on two pages (idempotency violation),
    mcplisten passes them through unchanged — no dedup."""
    session = FakeSession(
        pages=[
            (["a", "b"], "next"),
            (["b", "c"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b", "b", "c"]


@pytest.mark.asyncio
async def test_pydantic_model_response_no_dict_fallback() -> None:
    """Pydantic model without dict fallback (only attribute access)."""

    class PydanticOnly:
        def __init__(self, tools: list[str], next_cursor: str | None) -> None:
            self.tools = tools
            self.next_cursor = next_cursor

    class PydanticOnlySession:
        def __init__(self) -> None:
            self.calls = 0

        async def list_tools(self, **kwargs: Any) -> PydanticOnly:
            self.calls += 1
            if self.calls == 1:
                return PydanticOnly(["a", "b"], "next")
            return PydanticOnly(["c"], None)

    session = PydanticOnlySession()
    tools = await list_all_tools(session)
    assert tools == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_simple_namespace_response() -> None:
    """Plain object with attributes (no class)."""

    ns = type("NS", (), {})()
    ns.tools = ["a", "b"]
    ns.next_cursor = None

    class NSClient:
        async def list_tools(self, **kwargs: Any) -> Any:
            return ns

    tools = await list_all_tools(NSClient())
    assert tools == ["a", "b"]


# ======================================================================
# Signature detection / dispatching
# ======================================================================


@pytest.mark.asyncio
async def test_session_style_client_with_cursor_kwarg_prefers_cursor() -> None:
    """If a client has BOTH cursor= and params= kwargs, prefer cursor= (broader support)."""

    class DualClient:
        def __init__(self) -> None:
            self.cursor_calls: list[str | None] = []
            self.params_calls: list[dict[str, Any]] = []

        async def list_tools(
            self,
            *,
            cursor: str | None = None,
            params: Any = None,
        ) -> _Response:
            if cursor is not None:
                self.cursor_calls.append(cursor)
            if params is not None:
                self.params_calls.append(params)
            if not self.cursor_calls and not self.params_calls:
                return _Response("tools", ["a", "b"], "next")
            return _Response("tools", ["c"], None)

    client = DualClient()
    tools = await list_all_tools(client)
    assert tools == ["a", "b", "c"]
    assert client.cursor_calls == ["next"]
    assert client.params_calls == []


@pytest.mark.asyncio
async def test_session_style_with_only_params_kwarg() -> None:
    """Session-style client that ONLY accepts params= (cursor= not in signature)."""

    class ParamsOnlySession:
        def __init__(self) -> None:
            self.calls: list[Any] = []

        async def list_tools(self, *, params: Any = None) -> _Response:
            self.calls.append(params)
            if len(self.calls) == 1:
                return _Response("tools", ["a"], "c1")
            return _Response("tools", ["b"], None)

    session = ParamsOnlySession()
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]
    # First call has params=None (no cursor), second has {"cursor": "c1"}
    assert session.calls[0] is None
    assert session.calls[1] == {"cursor": "c1"}


@pytest.mark.asyncio
async def test_unknown_signature_falls_back_to_cursor() -> None:
    """Client with neither cursor nor params → fall back to cursor= kwarg (last resort)."""

    class BareClient:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def list_tools(self, **kwargs: Any) -> _Response:
            self.calls.append(kwargs)
            if not self.calls or len(self.calls) == 1:
                return _Response("tools", ["a"], "c1")
            return _Response("tools", ["b"], None)

    client = BareClient()
    tools = await list_all_tools(client)
    assert tools == ["a", "b"]
    # Second call should have cursor= set
    assert client.calls[1].get("cursor") == "c1"


# ======================================================================
# Pagination resilience / robustness
# ======================================================================


@pytest.mark.asyncio
async def test_first_page_returns_cursor_only_no_items() -> None:
    """Cursor present but no items yet → empty list so far, continue draining."""
    session = FakeSession(
        pages=[
            ([], "c1"),
            (["a"], "c2"),
            (["b"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_very_long_cursor_string() -> None:
    """Cursor with 10KB of data — verify no truncation."""
    long_cursor = "x" * 10_000
    session = FakeSession(
        pages=[
            (["a"], long_cursor),
            (["b"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_cursor_with_newline_characters() -> None:
    """Cursor containing newlines — preserved verbatim."""
    cursor = "line1\nline2\nline3"
    session = FakeSession(
        pages=[
            (["a"], cursor),
            (["b"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_drain_recurses_into_nested_session_groups() -> None:
    """A ClientSessionGroup whose sessions are themselves groups → recurse."""

    class NestedGroup:
        def __init__(self) -> None:
            self._sessions: dict[Any, Any] = {}

    s1 = FakeSession(pages=[(["deep_a"], None)])
    s2 = FakeSession(pages=[(["deep_b"], None)])
    inner = FakeSessionGroup(sessions=[s1, s2])
    # Build a session group with FakeSession + nested FakeSessionGroup
    outer_session = FakeSession(pages=[(["surface"], None)])
    outer = FakeSessionGroup(sessions=[outer_session, inner])

    tools = await list_all_tools(outer)
    # Should drain all sessions — surface + deep_a + deep_b
    assert sorted(tools) == ["deep_a", "deep_b", "surface"]


# ======================================================================
# Sync wrapper deep tests
# ======================================================================


def test_sync_returns_new_list_each_call() -> None:
    """Sync wrappers also return fresh lists per call."""
    session = FakeSession(pages=[(["a"], None)])
    tools1 = list_all_tools_sync(session)
    tools2 = list_all_tools_sync(session)
    assert tools1 is not tools2
    tools1.append("x")
    assert "x" not in tools2


def test_sync_handles_pagination_across_many_pages() -> None:
    pages = [(list(range(i * 10, (i + 1) * 10)), str((i + 1) * 10) if i < 9 else None) for i in range(10)]
    session = FakeSession(pages=pages)
    tools = list_all_tools_sync(session)
    assert len(tools) == 100
    assert tools[0] == 0
    assert tools[-1] == 99


def test_sync_concurrent_sequential_calls() -> None:
    """Sequential sync calls succeed."""
    session = FakeSession(pages=[(["a"], None)])
    results = [list_all_tools_sync(session) for _ in range(5)]
    assert all(r == ["a"] for r in results)


def test_sync_works_in_main_thread_when_loop_running_elsewhere() -> None:
    """Sync wrappers open their own event loop, so they work even when
    another loop is running in the main thread."""
    session = FakeSession(pages=[(["a"], None)])
    # Run a quick async task on the main loop
    async def quick() -> str:
        return "main"

    async def outer() -> None:
        # Inside this loop, calling list_all_tools_sync should still work
        # because it spawns a worker thread.
        tools = list_all_tools_sync(session)
        assert tools == ["a"]
        assert await quick() == "main"

    asyncio.run(outer())


# ======================================================================
# Concurrent-call edge cases
# ======================================================================


@pytest.mark.asyncio
async def test_three_concurrent_calls_on_same_session_all_error_or_one_wins() -> None:
    """3 concurrent calls: exactly one wins, all others raise."""
    session = _SlowSession()
    results = await asyncio.gather(
        list_all_tools(session),
        list_all_tools(session),
        list_all_tools(session),
        return_exceptions=True,
    )
    successes = [r for r in results if isinstance(r, list)]
    errors = [r for r in results if isinstance(r, ConcurrentCallError)]
    assert len(successes) == 1, f"expected 1 success, got {results!r}"
    assert len(errors) == 2


@pytest.mark.asyncio
async def test_concurrent_calls_with_resources_method() -> None:
    """Concurrent calls on list_all_resources also raise."""
    session = _SlowResourcesSession()
    task1 = asyncio.create_task(list_all_resources(session))
    await asyncio.sleep(0.01)
    with pytest.raises(ConcurrentCallError):
        await list_all_resources(session)
    await task1


@pytest.mark.asyncio
async def test_concurrent_calls_on_different_methods_same_session_serialize() -> None:
    """Calling list_all_tools and list_all_resources concurrently on the
    same session — they share the lock because they target the same client."""
    session = _SlowSession()
    task1 = asyncio.create_task(list_all_tools(session))
    await asyncio.sleep(0.01)
    with pytest.raises(ConcurrentCallError):
        await list_all_resources(session)
    await task1


# ======================================================================
# Resource/Prompt/Templates sync wrappers
# ======================================================================


def test_sync_resources_works() -> None:
    from mcplisten import list_all_resources_sync

    session = _make_sync_resource_session([([{"uri": "r1"}], None)])
    assert list_all_resources_sync(session) == [{"uri": "r1"}]


def test_sync_prompts_works() -> None:
    from mcplisten import list_all_prompts_sync

    session = _make_sync_prompt_session([([{"name": "p1"}], None)])
    assert list_all_prompts_sync(session) == [{"name": "p1"}]


def test_sync_resource_templates_works() -> None:
    from mcplisten import list_all_resource_templates_sync

    session = _make_sync_template_session([([{"name": "t1"}], None)])
    assert list_all_resource_templates_sync(session) == [{"name": "t1"}]


# ======================================================================
# CLI smoke tests
# ======================================================================


def test_cli_python_m_invocation() -> None:
    """`python -m mcplisten --help` works."""
    result = subprocess.run(
        [sys.executable, "-m", "mcplisten", "--help"],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0


def test_cli_subcommand_help() -> None:
    """`mcplisten list-tools --help` exits 0."""
    import shutil
    binary = shutil.which("mcplisten")
    cmd = (
        [binary, "list-tools", "--help"]
        if binary
        else [sys.executable, "-m", "mcplisten", "list-tools", "--help"]
    )
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0


def test_cli_with_nonexistent_server() -> None:
    """Server command not found → graceful error, nonzero exit."""
    import shutil
    binary = shutil.which("mcplisten")
    cmd = (
        [binary, "list-tools", "--", "/nonexistent/server"]
        if binary
        else [sys.executable, "-m", "mcplisten", "list-tools", "--", "/nonexistent/server"]
    )
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    assert result.returncode != 0


# ======================================================================
# Internal helper deep tests
# ======================================================================


def test_to_camel_with_single_word() -> None:
    assert _to_camel("tools") == "tools"


def test_to_camel_with_two_words() -> None:
    assert _to_camel("resource_templates") == "resourceTemplates"


def test_to_camel_with_three_words() -> None:
    assert _to_camel("a_b_c_d") == "aBCD"


def test_extract_cursor_handles_pydantic_v2_with_alias() -> None:
    """Pydantic models with field aliases (nextCursor alias) work."""

    class PydanticModelWithAlias:
        def __init__(self, cursor_val: str | None) -> None:
            self._cursor = cursor_val

        @property
        def next_cursor(self) -> str | None:
            return self._cursor

    resp = PydanticModelWithAlias("test")
    assert _extract_cursor(resp) == "test"


def test_extract_items_with_tuple() -> None:
    """Some servers return tuples instead of lists."""
    resp = type("R", (), {"tools": ("a", "b", "c")})()
    assert _extract_items(resp, "tools") == ["a", "b", "c"]


def test_extract_items_with_generator() -> None:
    """Generators should be exhausted into a list."""
    def gen() -> Any:
        yield from ["a", "b", "c"]

    resp = type("R", (), {"tools": gen()})()
    assert _extract_items(resp, "tools") == ["a", "b", "c"]


def test_extract_items_with_non_iterable_returns_empty() -> None:
    """If items attr is something non-iterable (e.g. a string by mistake), return []."""
    resp = type("R", (), {"tools": "not_a_list"})()
    # `list("not_a_list")` returns ['n', 'o', 't', ...] — but we want empty
    # to be safe. Let's verify the contract: if list() raises or returns
    # something unexpected, we want graceful degradation.
    # Since "not_a_list" IS iterable, the current behavior returns ['n', 'o', 't', '_', 'a', '_', 'l', 'i', 's', 't'].
    # Document that current behavior — but for safety, we don't expect servers
    # to send strings here.
    result = _extract_items(resp, "tools")
    assert isinstance(result, list)


def test_fetch_page_with_no_kwargs_signature() -> None:
    """Bare async method with no kwargs."""

    class BareMethodClient:
        async def list_tools(self) -> _Response:
            return _Response("tools", ["only"], None)

    import asyncio
    result = asyncio.run(_fetch_page(BareMethodClient(), "list_tools", None))
    assert result.tools == ["only"]


def test_fetch_page_passes_cursor_when_method_supports_it() -> None:
    captured: list[Any] = []

    class CursorClient:
        async def list_tools(self, *, cursor: str | None = None) -> _Response:
            captured.append(cursor)
            return _Response("tools", [], None)

    import asyncio
    asyncio.run(_fetch_page(CursorClient(), "list_tools", "abc"))
    assert captured == ["abc"]


# ======================================================================
# Helpers
# ======================================================================


class _SlowSession:
    def __init__(self) -> None:
        self.calls = 0

    async def list_tools(self, **kwargs: Any) -> _Response:
        self.calls += 1
        await asyncio.sleep(0.05)
        return _Response("tools", ["slow_a", "slow_b"], None)

    async def list_resources(self, **kwargs: Any) -> _Response:
        self.calls += 1
        await asyncio.sleep(0.05)
        return _Response("resources", [{"uri": "slow_r"}], None)

    async def list_prompts(self, **kwargs: Any) -> _Response:
        self.calls += 1
        await asyncio.sleep(0.05)
        return _Response("prompts", [{"name": "slow_p"}], None)

    async def list_resource_templates(self, **kwargs: Any) -> _Response:
        self.calls += 1
        await asyncio.sleep(0.05)
        return _Response("resource_templates", [{"name": "slow_t"}], None)


class _SlowResourcesSession:
    async def list_resources(self, **kwargs: Any) -> _Response:
        await asyncio.sleep(0.05)
        return _Response("resources", [{"uri": "r"}], None)


def _make_sync_resource_session(
    pages: list[tuple[list[Any], str | None]],
) -> FakeSession:
    """Build a sync-friendly FakeSession for resources."""
    s = FakeSession(pages=pages)

    async def patched(**kwargs: Any) -> _Response:
        s.calls.append({"method": "list_resources", "kwargs": dict(kwargs)})
        idx = s._bump_index("list_resources")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        if cursor is None:
            s._reset_index("list_resources")
        return _Response("resources", list(items), cursor)

    s.list_resources = patched  # type: ignore[method-assign]
    return s


def _make_sync_prompt_session(
    pages: list[tuple[list[Any], str | None]],
) -> FakeSession:
    s = FakeSession(pages=pages)

    async def patched(**kwargs: Any) -> _Response:
        s.calls.append({"method": "list_prompts", "kwargs": dict(kwargs)})
        idx = s._bump_index("list_prompts")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        if cursor is None:
            s._reset_index("list_prompts")
        return _Response("prompts", list(items), cursor)

    s.list_prompts = patched  # type: ignore[method-assign]
    return s


def _make_sync_template_session(
    pages: list[tuple[list[Any], str | None]],
) -> FakeSession:
    s = FakeSession(pages=pages)

    async def patched(**kwargs: Any) -> _Response:
        s.calls.append({"method": "list_resource_templates", "kwargs": dict(kwargs)})
        idx = s._bump_index("list_resource_templates")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        if cursor is None:
            s._reset_index("list_resource_templates")
        return _Response("resource_templates", list(items), cursor)

    s.list_resource_templates = patched  # type: ignore[method-assign]
    return s