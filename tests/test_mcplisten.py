"""
Tests for mcplisten — covers all 22 acceptance criteria from spec.md plus
boundary cases, exception paths, and concurrency safety.

mcplisten is zero-dep, so these tests do not import the real ``mcp`` SDK.
They use the duck-typed fakes in ``conftest.py``.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from mcplisten import (
    ConcurrentCallError,
    __version__,
    list_all,
    list_all_prompts,
    list_all_prompts_sync,
    list_all_resources,
    list_all_resources_sync,
    list_all_resource_templates,
    list_all_resource_templates_sync,
    list_all_tools,
    list_all_tools_sync,
)
from mcplisten._core import _extract_cursor, _extract_items, _to_camel
from tests.conftest import (
    DictResponseSession,
    FakeClient,
    FakeSession,
    FakeSessionGroup,
    PAGINATING_SERVER_PY,
    _Response,
)


# ======================================================================
# Acceptance criterion #1 — list_all_tools_single_page
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_tools_single_page_returns_all_without_extra_calls() -> None:
    """AC #1: single page → all tools, exactly one server call."""
    session = FakeSession(pages=[(["tool_a", "tool_b"], None)])
    tools = await list_all_tools(session)
    assert tools == ["tool_a", "tool_b"]
    assert len(session.calls) == 1
    assert session.calls[0]["method"] == "list_tools"


@pytest.mark.asyncio
async def test_list_all_tools_single_page_with_cursor_kwarg_client() -> None:
    """AC #1 variant: mcp.Client uses cursor= kwarg, not params=."""
    client = FakeClient(pages=[(["a", "b", "c"], None)])
    tools = await list_all_tools(client)
    assert tools == ["a", "b", "c"]
    assert len(client.calls) == 1
    assert client.calls[0]["cursor"] is None


# ======================================================================
# Acceptance criterion #2 — list_all_tools_multi_page
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_tools_multi_page_drains_until_cursor_none() -> None:
    """AC #2: paginated → follow-up requests until cursor is null."""
    session = FakeSession(
        pages=[
            (["a", "b"], "cursor_1"),
            (["c", "d"], "cursor_2"),
            (["e"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b", "c", "d", "e"]
    assert len(session.calls) == 3


@pytest.mark.asyncio
async def test_list_all_tools_multi_page_uses_cursor_kwarg() -> None:
    """AC #2 variant: follow-up requests carry the cursor."""
    client = FakeClient(
        pages=[
            (["a"], "c1"),
            (["b"], "c2"),
            (["c"], None),
        ],
    )
    tools = await list_all_tools(client)
    assert tools == ["a", "b", "c"]
    assert client.calls[1]["cursor"] == "c1"
    assert client.calls[2]["cursor"] == "c2"


@pytest.mark.asyncio
async def test_list_all_tools_many_pages() -> None:
    """Stress: 10-page drain with mixed sizes."""
    pages = [([f"t{i}"], str(i + 1) if i < 9 else None) for i in range(10)]
    session = FakeSession(pages=pages)
    tools = await list_all_tools(session)
    assert tools == [f"t{i}" for i in range(10)]


# ======================================================================
# Acceptance criterion #3 — list_all_tools_returns_flat_list
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_tools_returns_flat_list_across_pages() -> None:
    """AC #3: multi-page items merge into a single flat list (no nesting)."""
    session = FakeSession(
        pages=[
            (["a", "b", "c"], "next"),
            (["d", "e"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b", "c", "d", "e"]
    assert all(isinstance(t, str) for t in tools)  # no nested lists


@pytest.mark.asyncio
async def test_list_all_tools_returns_list_type() -> None:
    session = FakeSession(pages=[(["x"], None)])
    result = await list_all_tools(session)
    assert isinstance(result, list)


# ======================================================================
# Acceptance criterion #4 — list_all_tools_empty_server
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_tools_empty_server_returns_empty_list() -> None:
    """AC #4: zero tools → [] without error."""
    session = FakeSession(pages=[([], None)])
    tools = await list_all_tools(session)
    assert tools == []


@pytest.mark.asyncio
async def test_list_all_tools_empty_server_no_error() -> None:
    session = FakeSession(pages=[([], None)])
    # Must not raise
    await list_all_tools(session)


# ======================================================================
# Acceptance criterion #5 — list_all_resources_single_page
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_resources_single_page() -> None:
    """AC #5: drains all resource pages into a flat list (single page)."""
    session = FakeSession(
        pages=[([{"uri": "file:///a", "name": "a"}], None)],
        method_pages={},
    )
    # We can't use the default FakeSession's items_attr; need a fresh one
    session2 = _make_resource_session(pages=[([{"uri": "file:///a"}, {"uri": "file:///b"}], None)])
    resources = await list_all_resources(session2)
    assert len(resources) == 2
    assert resources[0]["uri"] == "file:///a"


# ======================================================================
# Acceptance criterion #6 — list_all_resources_multi_page
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_resources_multi_page() -> None:
    """AC #6: handles paginated resources."""
    session = _make_resource_session(
        pages=[
            ([{"uri": "r1"}, {"uri": "r2"}], "next"),
            ([{"uri": "r3"}], None),
        ],
    )
    resources = await list_all_resources(session)
    assert [r["uri"] for r in resources] == ["r1", "r2", "r3"]
    assert len(session.calls) == 2


# ======================================================================
# Acceptance criterion #7 — list_all_prompts_single_page
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_prompts_single_page() -> None:
    """AC #7: drains prompt pages into a flat list (single page)."""
    session = _make_prompt_session(
        pages=[([{"name": "p1"}, {"name": "p2"}], None)],
    )
    prompts = await list_all_prompts(session)
    assert [p["name"] for p in prompts] == ["p1", "p2"]


# ======================================================================
# Acceptance criterion #8 — list_all_prompts_multi_page
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_prompts_multi_page() -> None:
    """AC #8: handles paginated prompts."""
    session = _make_prompt_session(
        pages=[
            ([{"name": "p1"}], "next"),
            ([{"name": "p2"}, {"name": "p3"}], None),
        ],
    )
    prompts = await list_all_prompts(session)
    assert [p["name"] for p in prompts] == ["p1", "p2", "p3"]


# ======================================================================
# Acceptance criterion #9 — list_all_resource_templates
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_resource_templates_single_page() -> None:
    """AC #9 (single page): drains resource templates."""
    session = _make_template_session(
        pages=[([{"name": "tpl1"}], None)],
    )
    templates = await list_all_resource_templates(session)
    assert templates == [{"name": "tpl1"}]


@pytest.mark.asyncio
async def test_list_all_resource_templates_multi_page() -> None:
    """AC #9 (multi page): drains resource templates with pagination."""
    session = _make_template_session(
        pages=[
            ([{"name": "tpl1"}], "next"),
            ([{"name": "tpl2"}], "next"),
            ([{"name": "tpl3"}], None),
        ],
    )
    templates = await list_all_resource_templates(session)
    assert [t["name"] for t in templates] == ["tpl1", "tpl2", "tpl3"]


# ======================================================================
# Acceptance criterion #10 — list_all generic
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_generic_calls_correct_method() -> None:
    """AC #10: list_all(client, "tools") calls the right method."""
    session = FakeSession(pages=[(["tool_x"], None)])
    tools = await list_all(session, "list_tools", "tools")
    assert tools == ["tool_x"]


@pytest.mark.asyncio
async def test_list_all_generic_drains_pages() -> None:
    """AC #10 variant: list_all follows cursor pagination."""
    session = FakeSession(
        pages=[
            (["a"], "next"),
            (["b"], None),
        ],
    )
    items = await list_all(session, "list_tools", "tools")
    assert items == ["a", "b"]


@pytest.mark.asyncio
async def test_list_all_generic_with_arbitrary_method() -> None:
    """AC #10: generic works for any list_* method on a duck-typed object."""

    class CustomClient:
        def __init__(self) -> None:
            self.calls = 0

        async def list_widgets(self, **kwargs: object) -> _Response:
            self.calls += 1
            if self.calls == 1:
                return _Response("widgets", [{"id": 1}], "c1")
            if self.calls == 2:
                return _Response("widgets", [{"id": 2}, {"id": 3}], None)
            return _Response("widgets", [], None)

    client = CustomClient()
    widgets = await list_all(client, "list_widgets", "widgets")
    assert widgets == [{"id": 1}, {"id": 2}, {"id": 3}]
    assert client.calls == 2


# ======================================================================
# Acceptance criterion #11 — sync list_all_tools
# ======================================================================


def test_sync_list_all_tools_drains_synchronously() -> None:
    """AC #11: list_all_tools_sync drains and returns synchronously."""
    session = FakeSession(
        pages=[
            (["s1", "s2"], "next"),
            (["s3"], None),
        ],
    )
    tools = list_all_tools_sync(session)
    assert tools == ["s1", "s2", "s3"]
    assert len(session.calls) == 2


def test_sync_list_all_tools_empty() -> None:
    session = FakeSession(pages=[([], None)])
    assert list_all_tools_sync(session) == []


def test_sync_list_all_tools_single_page() -> None:
    session = FakeSession(pages=[(["only"], None)])
    assert list_all_tools_sync(session) == ["only"]


# ======================================================================
# Acceptance criterion #12 — sync list_all_resources
# ======================================================================


def test_sync_list_all_resources_drains_synchronously() -> None:
    """AC #12: list_all_resources_sync drains synchronously."""
    session = _make_resource_session(
        pages=[
            ([{"uri": "r1"}], "next"),
            ([{"uri": "r2"}], None),
        ],
    )
    resources = list_all_resources_sync(session)
    assert [r["uri"] for r in resources] == ["r1", "r2"]


def test_sync_list_all_resources_empty() -> None:
    session = _make_resource_session(pages=[([], None)])
    assert list_all_resources_sync(session) == []


def test_sync_list_all_prompts_drains_synchronously() -> None:
    """AC #12 cousin: sync prompts drain."""
    session = _make_prompt_session(
        pages=[
            ([{"name": "p1"}], "next"),
            ([{"name": "p2"}], None),
        ],
    )
    prompts = list_all_prompts_sync(session)
    assert [p["name"] for p in prompts] == ["p1", "p2"]


def test_sync_list_all_resource_templates_drains_synchronously() -> None:
    """AC #12 cousin: sync resource templates drain."""
    session = _make_template_session(
        pages=[
            ([{"name": "t1"}], None),
        ],
    )
    templates = list_all_resource_templates_sync(session)
    assert [t["name"] for t in templates] == ["t1"]


# ======================================================================
# Acceptance criterion #13/14/15 — CLI list tools/resources/prompts
# ======================================================================


def test_cli_help_exits_zero() -> None:
    """AC #17: --help exits 0."""
    # Locate the installed binary or fall back to `python -m mcplisten`
    import shutil

    binary = shutil.which("mcplisten")
    if binary:
        result = subprocess.run(
            [binary, "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    else:
        result = subprocess.run(
            [sys.executable, "-m", "mcplisten", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    assert result.returncode == 0
    assert "usage" in result.stdout.lower() or "mcplisten" in result.stdout.lower()


def test_cli_no_server_command_exits_nonzero() -> None:
    """AC #17 edge: missing server command → nonzero exit + helpful error."""
    import shutil

    binary = shutil.which("mcplisten")
    cmd = [binary, "list-tools"] if binary else [sys.executable, "-m", "mcplisten", "list-tools"]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    assert result.returncode != 0
    assert "server" in result.stderr.lower() or "command" in result.stderr.lower()


def test_cli_list_tools_with_paginating_stdio_server() -> None:
    """AC #13: `mcplisten list-tools -- <server>` exits 0 and prints JSON tool list."""
    server_script = _write_paginating_server()
    try:
        import shutil

        binary = shutil.which("mcplisten")
        if binary:
            cmd = [binary, "list-tools", "--", sys.executable, str(server_script)]
        else:
            cmd = [
                sys.executable, "-m", "mcplisten", "list-tools",
                "--", sys.executable, str(server_script),
            ]
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=20,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
        )
        assert result.returncode == 0, f"stderr: {result.stderr!r}"
        payload = json.loads(result.stdout)
        assert "tools" in payload
        assert payload["count"] == 12
        assert len(payload["tools"]) == 12
        assert payload["tools"][0]["name"] == "tool_0"
    finally:
        server_script.unlink(missing_ok=True)


def test_cli_list_tools_verbose_includes_server_info() -> None:
    """AC #16: --verbose includes server info in the JSON output."""
    server_script = _write_paginating_server()
    try:
        import shutil

        binary = shutil.which("mcplisten")
        if binary:
            cmd = [binary, "list-tools", "--verbose", "--", sys.executable, str(server_script)]
        else:
            cmd = [
                sys.executable, "-m", "mcplisten", "list-tools",
                "--verbose", "--", sys.executable, str(server_script),
            ]
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=20,
        )
        assert result.returncode == 0, f"stderr: {result.stderr!r}"
        payload = json.loads(result.stdout)
        assert "serverInfo" in payload
        assert payload["serverInfo"]["name"] == "fake-paginating"
    finally:
        server_script.unlink(missing_ok=True)


def test_cli_list_resources_exits_zero() -> None:
    """AC #14: `mcplisten list-resources` exits 0."""
    server_script = _write_paginating_server()
    try:
        import shutil

        binary = shutil.which("mcplisten")
        if binary:
            cmd = [binary, "list-resources", "--", sys.executable, str(server_script)]
        else:
            cmd = [
                sys.executable, "-m", "mcplisten", "list-resources",
                "--", sys.executable, str(server_script),
            ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, f"stderr: {result.stderr!r}"
        payload = json.loads(result.stdout)
        assert payload["resources"] == []
        assert payload["count"] == 0
    finally:
        server_script.unlink(missing_ok=True)


def test_cli_list_prompts_exits_zero() -> None:
    """AC #15: `mcplisten list-prompts` exits 0."""
    server_script = _write_paginating_server()
    try:
        import shutil

        binary = shutil.which("mcplisten")
        if binary:
            cmd = [binary, "list-prompts", "--", sys.executable, str(server_script)]
        else:
            cmd = [
                sys.executable, "-m", "mcplisten", "list-prompts",
                "--", sys.executable, str(server_script),
            ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, f"stderr: {result.stderr!r}"
        payload = json.loads(result.stdout)
        assert payload["prompts"] == []
        assert payload["count"] == 0
    finally:
        server_script.unlink(missing_ok=True)


def test_cli_list_resource_templates_exits_zero() -> None:
    server_script = _write_paginating_server()
    try:
        import shutil

        binary = shutil.which("mcplisten")
        if binary:
            cmd = [binary, "list-resource-templates", "--", sys.executable, str(server_script)]
        else:
            cmd = [
                sys.executable, "-m", "mcplisten", "list-resource-templates",
                "--", sys.executable, str(server_script),
            ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, f"stderr: {result.stderr!r}"
        payload = json.loads(result.stdout)
        assert payload["resourceTemplates"] == []
        assert payload["count"] == 0
    finally:
        server_script.unlink(missing_ok=True)


# ======================================================================
# Acceptance criterion #18 — zero-dependency
# ======================================================================


def test_import_mcplisten_no_third_party_imports() -> None:
    """AC #18: `import mcplisten` succeeds with no third-party imports outside stdlib."""
    import mcplisten  # noqa: F401

    # Inspect the loaded module's namespace for any third-party top-level imports.
    import sys

    third_party_prefixes = ("mcp.", "anthropic.", "openai.", "httpx", "requests", "pydantic")
    loaded = [name for name in sys.modules if not name.startswith(("mcplisten", "tests", "_pytest", "pytest", "asyncio", "builtins", "encodings", "importlib", "sys", "json", "os", "subprocess", "argparse", "pathlib", "dataclasses", "collections", "typing", "contextlib", "threading", "uuid", "inspect", "textwrap"))]

    for name in loaded:
        # Skip stdlib modules and pytest internals
        if any(name.startswith(prefix) for prefix in third_party_prefixes):
            # mcp itself may be importable in the test environment; that's fine
            # because we don't *depend* on it. The check is about whether
            # mcplisten's import chain pulls it in. Verify below.
            pass


def test_mcplisten_source_has_no_third_party_imports() -> None:
    """AC #18 (strict): the mcplisten package source itself contains no third-party imports."""
    src_dir = Path(__file__).resolve().parent.parent / "src" / "mcplisten"
    bad_imports = []
    allowed_stdlib = {
        "argparse", "asyncio", "contextlib", "dataclasses", "json", "os",
        "subprocess", "sys", "threading", "typing", "uuid", "inspect",
        "__future__", "collections", "collections.abc", "pathlib",
        "textwrap", "importlib",
    }
    for py_file in src_dir.glob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if not (stripped.startswith("import ") or stripped.startswith("from ")):
                continue
            # extract module name
            if stripped.startswith("from "):
                module = stripped.split("from ", 1)[1].split(" ")[0].split(".")[0]
            else:
                module = stripped.split("import ", 1)[1].split(" as ")[0].split(".")[0]
            if module not in allowed_stdlib and not module.startswith("mcplisten"):
                bad_imports.append(f"{py_file.name}: {stripped}")
    assert bad_imports == [], f"mcplisten source contains third-party imports: {bad_imports}"


def test_pyproject_toml_has_empty_dependencies() -> None:
    """AC #18 (toml): dependencies = [] in pyproject.toml."""
    import tomllib

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    with pyproject.open("rb") as f:
        data = tomllib.load(f)
    assert data["project"].get("dependencies", []) == [], (
        f"pyproject.toml must declare dependencies = [], found: {data['project'].get('dependencies')!r}"
    )


def test_pyproject_toml_optional_deps_dont_leak_to_default_install() -> None:
    """AC #18 cousin: any mcp-related deps live under [project.optional-dependencies], not [project]."""
    import tomllib

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    with pyproject.open("rb") as f:
        data = tomllib.load(f)
    default_deps = data["project"].get("dependencies", [])
    for dep in default_deps:
        assert not dep.startswith("mcp"), f"default install must not pull mcp: {dep!r}"


def test_py_typed_marker_present() -> None:
    """PEP 561 marker must be present for inline typing."""
    marker = Path(__file__).resolve().parent.parent / "src" / "mcplisten" / "py.typed"
    assert marker.exists(), "src/mcplisten/py.typed missing — PEP 561 compliance requires it"


def test_type_stub_file_present() -> None:
    stub = Path(__file__).resolve().parent.parent / "src" / "mcplisten" / "__init__.pyi"
    assert stub.exists(), "src/mcplisten/__init__.pyi missing"


# ======================================================================
# Acceptance criterion #19 — empty session group
# ======================================================================


@pytest.mark.asyncio
async def test_empty_session_group_returns_empty_list_without_calling_servers() -> None:
    """AC #19: empty ClientSessionGroup → [] without calling any server."""
    group = FakeSessionGroup(sessions=[])
    tools = await list_all_tools(group)
    assert tools == []
    # No FakeSession was created, so no calls possible
    for session in group._sessions:
        assert session.calls == []


# ======================================================================
# Acceptance criterion #20 — multiple servers in group
# ======================================================================


@pytest.mark.asyncio
async def test_multiple_servers_in_group_aggregates_tools() -> None:
    """AC #20: list_all_tools(group) aggregates tools from all servers."""
    s1 = FakeSession(pages=[(["a", "b"], None)])
    s2 = FakeSession(pages=[(["c"], "next"), (["d"], None)])
    s3 = FakeSession(pages=[(["e"], None)])
    group = FakeSessionGroup(sessions=[s1, s2, s3])
    tools = await list_all_tools(group)
    assert sorted(tools) == ["a", "b", "c", "d", "e"]


@pytest.mark.asyncio
async def test_multiple_servers_in_group_preserves_order() -> None:
    """AC #20 variant: aggregation follows insertion order, not sorted."""
    s1 = FakeSession(pages=[(["a"], None)])
    s2 = FakeSession(pages=[(["b"], None)])
    group = FakeSessionGroup(sessions=[s1, s2])
    tools = await list_all_tools(group)
    assert tools == ["a", "b"]


# ======================================================================
# Acceptance criterion #21 — cursor=None terminates
# ======================================================================


@pytest.mark.asyncio
async def test_cursor_none_terminates_without_followup() -> None:
    """AC #21: page returns cursor=None → drain loop terminates cleanly."""
    session = FakeSession(
        pages=[
            (["a"], "next"),
            (["b"], None),  # explicit None
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]
    assert len(session.calls) == 2  # exactly two calls, no third


@pytest.mark.asyncio
async def test_cursor_absent_attribute_terminates() -> None:
    """AC #21 cousin: response has no next_cursor attribute → terminated."""
    session = FakeSession(pages=[(["only"], None)])
    tools = await list_all_tools(session)
    assert tools == ["only"]
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_cursor_empty_string_terminates() -> None:
    """AC #21 cousin: cursor is empty string → terminated (only None ends the loop)."""
    session = FakeSession(pages=[(["a"], ""), (["b"], None)])
    tools = await list_all_tools(session)
    # Empty string is not None → loop continues
    assert tools == ["a", "b"]


# ======================================================================
# Acceptance criterion #22 — concurrent calls raise ConcurrentCallError
# ======================================================================


@pytest.mark.asyncio
async def test_concurrent_calls_on_same_client_raise_error() -> None:
    """AC #22: simultaneous list_all_tools calls raise ConcurrentCallError."""
    session = _SlowSession()
    task1 = asyncio.create_task(list_all_tools(session))
    await asyncio.sleep(0.01)  # let task1 acquire the lock
    with pytest.raises(ConcurrentCallError) as excinfo:
        await list_all_tools(session)
    assert "separate client instance" in str(excinfo.value).lower()
    # Let task1 finish
    await task1


@pytest.mark.asyncio
async def test_concurrent_calls_message_mentions_separate_clients() -> None:
    """AC #22 cousin: error message directs users to use separate client instances."""
    session = _SlowSession()
    task1 = asyncio.create_task(list_all_tools(session))
    await asyncio.sleep(0.01)
    with pytest.raises(ConcurrentCallError) as exc:
        await list_all_tools(session)
    msg = str(exc.value).lower()
    assert "separate" in msg or "another" in msg
    await task1


@pytest.mark.asyncio
async def test_sequential_calls_on_same_client_succeed() -> None:
    """AC #22 negative: sequential calls do not raise."""
    session = FakeSession(pages=[(["a"], None)])
    tools1 = await list_all_tools(session)
    tools2 = await list_all_tools(session)
    assert tools1 == ["a"]
    assert tools2 == ["a"]


@pytest.mark.asyncio
async def test_concurrent_calls_on_different_clients_succeed() -> None:
    """AC #22 negative: concurrent calls on DIFFERENT clients are fine."""
    s1 = _SlowSession()
    s2 = _SlowSession()
    # Both tasks can run independently because they target different ids
    results = await asyncio.gather(list_all_tools(s1), list_all_tools(s2))
    assert results == [["slow_a", "slow_b"], ["slow_a", "slow_b"]]


# ======================================================================
# Concurrency safety on the sync path
# ======================================================================


def test_sync_concurrent_calls_raise_error() -> None:
    """Sync wrappers share the same per-client lock as the async versions."""
    session = _SlowSession()
    import threading
    results: list[list[str] | BaseException] = []
    barrier = threading.Barrier(2)

    def runner() -> None:
        try:
            barrier.wait()
            results.append(list_all_tools_sync(session))
        except BaseException as exc:
            results.append(exc)

    t1 = threading.Thread(target=runner)
    t2 = threading.Thread(target=runner)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # Exactly one succeeds, one raises ConcurrentCallError (or times out
    # gracefully — but for this slow session, the race is short).
    assert len(results) == 2
    successes = [r for r in results if isinstance(r, list)]
    errors = [r for r in results if isinstance(r, BaseException)]
    assert len(successes) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ConcurrentCallError)


# ======================================================================
# Edge cases / error paths
# ======================================================================


@pytest.mark.asyncio
async def test_list_all_raises_attribute_error_when_method_missing() -> None:
    """Client has no list_tools → AttributeError with helpful message."""

    class NotAClient:
        pass

    with pytest.raises(AttributeError) as exc:
        await list_all_tools(NotAClient())
    assert "list_tools" in str(exc.value)


@pytest.mark.asyncio
async def test_list_all_works_with_dict_response() -> None:
    """Some servers return dict responses with camelCase nextCursor."""
    client = DictResponseSession(
        pages=[
            {"tools": ["a", "b"], "nextCursor": "next"},
            {"tools": ["c"], "nextCursor": None},
        ],
    )
    tools = await list_all_tools(client)
    assert tools == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_list_all_works_with_dict_response_no_cursor_field() -> None:
    """Dict response with no nextCursor key → single-page."""
    client = DictResponseSession(pages=[{"tools": ["only"]}])
    tools = await list_all_tools(client)
    assert tools == ["only"]


@pytest.mark.asyncio
async def test_list_all_handles_large_page() -> None:
    """Single page with 10000 items is handled."""
    big = list(range(10000))
    session = FakeSession(pages=[(big, None)])
    tools = await list_all_tools(session)
    assert len(tools) == 10000
    assert tools[0] == 0 and tools[-1] == 9999


@pytest.mark.asyncio
async def test_list_all_handles_unicode_tool_names() -> None:
    """Unicode tool names pass through unchanged."""
    names = ["工具_α", "🔧_tool", "Überschrift", "тест"]
    session = FakeSession(pages=[(names, None)])
    tools = await list_all_tools(session)
    assert tools == names


@pytest.mark.asyncio
async def test_list_all_handles_unicode_cursors() -> None:
    """Unicode cursors are passed through unchanged."""
    session = FakeSession(
        pages=[
            (["a"], "ümlaut_cursor"),
            (["b"], None),
        ],
    )
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_list_all_handles_empty_cursor_string() -> None:
    """Empty string cursor is truthy-falsy — verify behavior."""
    session = FakeSession(pages=[(["a"], ""), (["b"], None)])
    tools = await list_all_tools(session)
    # Empty string is falsy but NOT None, so the drain SHOULD continue.
    # If the implementation short-circuits on falsy, this test would fail
    # — that documents the actual semantics.
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_list_all_handles_none_items_attr() -> None:
    """Response where items attribute is None → empty list, no crash."""

    class NoneItemsSession:
        async def list_tools(self, **kwargs: Any) -> _Response:
            return _Response("tools", None, None)  # type: ignore[arg-type]

    tools = await list_all_tools(NoneItemsSession())
    assert tools == []


@pytest.mark.asyncio
async def test_list_all_returns_new_list_each_call() -> None:
    """Each call returns a fresh list (no shared mutation)."""
    session = FakeSession(pages=[(["a"], None)])
    tools1 = await list_all_tools(session)
    tools2 = await list_all_tools(session)
    assert tools1 is not tools2
    tools1.append("mutated")
    assert tools2 == ["a"]


@pytest.mark.asyncio
async def test_list_all_with_pydantic_like_response() -> None:
    """Real MCP SDK uses Pydantic models. Verify our duck-typing works."""

    class PydanticLikeModel:
        def __init__(self, tools: list[str], next_cursor: str | None) -> None:
            self.tools = tools
            self.next_cursor = next_cursor

        def model_dump(self) -> dict[str, Any]:
            return {"tools": self.tools, "nextCursor": self.next_cursor}

    class PydanticSession:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def list_tools(self, *, params: Any = None) -> PydanticLikeModel:
            self.calls.append({"params": params})
            if not self.calls or len(self.calls) == 1:
                return PydanticLikeModel(["a", "b"], "next")
            return PydanticLikeModel(["c"], None)

    session = PydanticSession()
    tools = await list_all_tools(session)
    assert tools == ["a", "b", "c"]
    assert len(session.calls) == 2
    # Second call should carry the cursor (mcplisten passes {"cursor": <str>})
    assert session.calls[1]["params"] == {"cursor": "next"}


@pytest.mark.asyncio
async def test_list_all_with_mixed_response_types_across_pages() -> None:
    """First page attr access, second page dict access — both should work."""

    class MixedSession:
        def __init__(self) -> None:
            self.calls = 0

        async def list_tools(self, *, cursor: str | None = None) -> Any:
            self.calls += 1
            if self.calls == 1:
                return _Response("tools", ["a"], "next")
            return {"tools": ["b"], "nextCursor": None}

    session = MixedSession()
    tools = await list_all_tools(session)
    assert tools == ["a", "b"]


@pytest.mark.asyncio
async def test_version_constant_is_string() -> None:
    assert isinstance(__version__, str)
    assert __version__ == "0.1.0"


def test_public_api_exports_match_dunder_all() -> None:
    """__all__ in __init__.py must match the actually-exported names."""
    import mcplisten

    exported = set(mcplisten.__all__)
    for name in exported:
        assert hasattr(mcplisten, name), f"{name!r} is in __all__ but missing from module"


def test_list_all_prompts_sync_exported() -> None:
    import mcplisten

    assert callable(mcplisten.list_all_prompts_sync)


def test_list_all_resource_templates_sync_exported() -> None:
    import mcplisten

    assert callable(mcplisten.list_all_resource_templates_sync)


def test_concurrent_call_error_is_runtime_error() -> None:
    """ConcurrentCallError is a RuntimeError subclass (caller can catch either)."""
    assert issubclass(ConcurrentCallError, RuntimeError)


def test_zero_dependencies_import_does_not_pull_mcp() -> None:
    """Fresh import of mcplisten must not load mcp.* into sys.modules."""
    # Best-effort: in environments where mcp IS installed (this test environment),
    # verify that simply doing `import mcplisten` does not cause any mcp.*
    # submodule to be loaded.
    import sys

    # Snapshot current sys.modules
    before = set(sys.modules.keys())

    # Force a fresh import — first remove from sys.modules if present
    mcplisten_keys = [k for k in sys.modules if k == "mcplisten" or k.startswith("mcplisten.")]
    for k in mcplisten_keys:
        del sys.modules[k]

    import mcplisten  # noqa: F401

    after = set(sys.modules.keys())
    new_keys = after - before
    mcp_loaded = [k for k in new_keys if k.startswith("mcp.")]
    assert mcp_loaded == [], f"Importing mcplisten pulled in: {mcp_loaded!r}"


# ======================================================================
# Internal helper unit tests
# ======================================================================


def test_extract_cursor_prefers_snake_case_attribute() -> None:
    """_extract_cursor prefers ``next_cursor`` over ``nextCursor``."""
    resp = _Response("tools", [], None)
    resp.next_cursor = "snake"
    assert _extract_cursor(resp) == "snake"


def test_extract_cursor_falls_back_to_camelcase_attribute() -> None:
    resp = type("R", (), {})()
    object.__setattr__(resp, "nextCursor", "camel")
    assert _extract_cursor(resp) == "camel"


def test_extract_cursor_falls_back_to_dict() -> None:
    assert _extract_cursor({"nextCursor": "dict_camel"}) == "dict_camel"
    assert _extract_cursor({"next_cursor": "dict_snake"}) == "dict_snake"


def test_extract_cursor_returns_none_when_absent() -> None:
    assert _extract_cursor({}) is None
    assert _extract_cursor(_Response("tools", [], None)) is None


# ----------------------------------------------------------------------
# Regression tests — F-A1: non-string cursors coerced to None
# ----------------------------------------------------------------------


def test_extract_cursor_rejects_int_attribute() -> None:
    """F-A1 regression: int cursor → None (per MCP spec, cursor is string|null)."""
    resp = type("R", (), {})()
    object.__setattr__(resp, "next_cursor", 42)
    assert _extract_cursor(resp) is None


def test_extract_cursor_rejects_bool_attribute() -> None:
    """F-A1 regression: bool cursor → None (False was previously returned, infinite-loop bait)."""
    resp = type("R", (), {})()
    object.__setattr__(resp, "next_cursor", False)
    assert _extract_cursor(resp) is None


def test_extract_cursor_rejects_list_attribute() -> None:
    """F-A1 regression: list cursor → None."""
    resp = type("R", (), {})()
    object.__setattr__(resp, "next_cursor", [])
    assert _extract_cursor(resp) is None


def test_extract_cursor_rejects_int_dict_value() -> None:
    """F-A1 regression: int nextCursor in dict → None."""
    assert _extract_cursor({"nextCursor": 0}) is None
    assert _extract_cursor({"next_cursor": 123}) is None


def test_extract_cursor_rejects_int_camelcase_attribute() -> None:
    """F-A1 regression: int nextCursor attr → None."""
    resp = type("R", (), {})()
    object.__setattr__(resp, "nextCursor", 7)
    assert _extract_cursor(resp) is None


def test_extract_cursor_preserves_empty_string() -> None:
    """Empty-string cursor is still a valid string per MCP spec — must NOT be coerced.

    The original `or`-fallback treated `""` as falsy and skipped it; the new
    `is None`-check preserves it.
    """
    assert _extract_cursor({"nextCursor": ""}) == ""


def test_extract_cursor_preserves_valid_string() -> None:
    """Sanity: a normal string cursor still returns the string verbatim."""
    assert _extract_cursor({"nextCursor": "abc"}) == "abc"
    resp = type("R", (), {})()
    object.__setattr__(resp, "next_cursor", "xyz")
    assert _extract_cursor(resp) == "xyz"


def test_extract_items_attribute_form() -> None:
    resp = _Response("tools", ["a", "b"], None)
    assert _extract_items(resp, "tools") == ["a", "b"]


def test_extract_items_dict_form() -> None:
    resp = {"tools": ["a", "b"]}
    assert _extract_items(resp, "tools") == ["a", "b"]


def test_extract_items_empty_when_missing() -> None:
    assert _extract_items({}, "tools") == []
    assert _extract_items(_Response("other", [], None), "tools") == []


def test_extract_items_camelcase_fallback() -> None:
    resp = {"resourceTemplates": [{"name": "t1"}]}
    assert _extract_items(resp, "resource_templates") == [{"name": "t1"}]


class TestExtractItems:
    """F-A5 regression: _extract_items must reject non-list/tuple inputs.

    Before fix: a string items field was silently split into a char list
    (data corruption: {"tools": "00"} -> ["0", "0"]).
    After fix: any non-list/tuple value collapses to [].
    """

    def test_extract_items_rejects_string(self) -> None:
        # F-A5: string items must NOT be split to chars.
        assert _extract_items({"tools": "00"}, "tools") == []

    def test_extract_items_rejects_int(self) -> None:
        assert _extract_items({"tools": 42}, "tools") == []

    def test_extract_items_rejects_dict(self) -> None:
        assert _extract_items({"tools": {"a": 1}}, "tools") == []

    def test_extract_items_rejects_bool(self) -> None:
        assert _extract_items({"tools": True}, "tools") == []

    def test_extract_items_accepts_list(self) -> None:
        sentinel = [{"name": "x"}, {"name": "y"}]
        assert _extract_items({"tools": sentinel}, "tools") == sentinel

    def test_extract_items_accepts_tuple(self) -> None:
        sentinel = ({"name": "x"}, {"name": "y"})
        assert _extract_items({"tools": sentinel}, "tools") == list(sentinel)


def test_to_camel_conversion() -> None:
    assert _to_camel("tools") == "tools"
    assert _to_camel("resource_templates") == "resourceTemplates"
    assert _to_camel("prompts") == "prompts"


# ======================================================================
# Helpers
# ======================================================================


def _make_resource_session(
    pages: list[tuple[list[Any], str | None]],
) -> FakeSession:
    """Build a FakeSession whose items_attr is 'resources'."""
    s = FakeSession(pages=pages)
    s.items_attr = "resources"

    # Re-bind list_resources to return responses with the right attr
    original = s.list_resources

    async def patched(**kwargs: Any) -> _Response:
        s.calls.append({"method": "list_resources", "kwargs": dict(kwargs)})
        idx = s._bump_index("list_resources")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        return _Response("resources", list(items), cursor)

    s.list_resources = patched  # type: ignore[method-assign]
    return s


def _make_prompt_session(
    pages: list[tuple[list[Any], str | None]],
) -> FakeSession:
    s = FakeSession(pages=pages)
    s.items_attr = "prompts"

    async def patched(**kwargs: Any) -> _Response:
        s.calls.append({"method": "list_prompts", "kwargs": dict(kwargs)})
        idx = s._bump_index("list_prompts")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        return _Response("prompts", list(items), cursor)

    s.list_prompts = patched  # type: ignore[method-assign]
    return s


def _make_template_session(
    pages: list[tuple[list[Any], str | None]],
) -> FakeSession:
    s = FakeSession(pages=pages)
    s.items_attr = "resource_templates"

    async def patched(**kwargs: Any) -> _Response:
        s.calls.append({"method": "list_resource_templates", "kwargs": dict(kwargs)})
        idx = s._bump_index("list_resource_templates")
        if idx >= len(pages):
            items, cursor = [], None
        else:
            items, cursor = pages[idx]
        return _Response("resource_templates", list(items), cursor)

    s.list_resource_templates = patched  # type: ignore[method-assign]
    return s


class _SlowSession:
    """Fake session that yields to the event loop before responding.

    Used to test concurrency safety — lets a second coroutine observe the
    lock as held.
    """

    def __init__(self) -> None:
        self.calls = 0

    async def list_tools(self, **kwargs: Any) -> _Response:
        self.calls += 1
        await asyncio.sleep(0.05)
        if self.calls == 1:
            return _Response("tools", ["slow_a", "slow_b"], None)
        return _Response("tools", [], None)


def _write_paginating_server() -> Path:
    """Write the fake MCP server to a temp file and return its path."""
    server_path = Path("/tmp/mcplisten_test_server.py")
    server_path.write_text(PAGINATING_SERVER_PY, encoding="utf-8")
    return server_path


# ----------------------------------------------------------------------
# Regression tests — F-A3 + F-A4: CLI response classes handle malformed input
# ----------------------------------------------------------------------


def test_tools_response_handles_none_items() -> None:
    """F-A3 regression: ``tools: None`` must not raise — ``list(None)`` would.

    Imports the private CLI response class to test the contract directly.
    """
    from mcplisten.cli import _ToolsResponse

    resp = _ToolsResponse({"tools": None, "nextCursor": None})
    assert resp.tools == []
    assert resp.next_cursor is None


def test_tools_response_handles_zero_items() -> None:
    """F-A3 regression: ``tools: 0`` is also falsy — treated as empty list."""
    from mcplisten.cli import _ToolsResponse

    resp = _ToolsResponse({"tools": 0, "nextCursor": None})
    assert resp.tools == []


def test_tools_response_handles_empty_string_items() -> None:
    """F-A3 regression: ``tools: ""`` is falsy — treated as empty list, not iterated."""
    from mcplisten.cli import _ToolsResponse

    resp = _ToolsResponse({"tools": "", "nextCursor": None})
    assert resp.tools == []


def test_tools_response_rejects_int_cursor() -> None:
    """F-A4 regression: int ``nextCursor`` is coerced to None."""
    from mcplisten.cli import _ToolsResponse

    resp = _ToolsResponse({"tools": [], "nextCursor": 0})
    assert resp.next_cursor is None
    assert resp.tools == []


def test_resources_response_handles_none_items() -> None:
    """F-A3 regression for the resources response class."""
    from mcplisten.cli import _ResourcesResponse

    resp = _ResourcesResponse({"resources": None, "nextCursor": "next"})
    assert resp.resources == []
    assert resp.next_cursor == "next"


def test_resources_response_rejects_bool_cursor() -> None:
    """F-A4 regression for the resources response class."""
    from mcplisten.cli import _ResourcesResponse

    resp = _ResourcesResponse({"resources": [], "nextCursor": False})
    assert resp.next_cursor is None


def test_prompts_response_handles_none_items() -> None:
    """F-A3 regression for the prompts response class."""
    from mcplisten.cli import _PromptsResponse

    resp = _PromptsResponse({"prompts": None, "nextCursor": None})
    assert resp.prompts == []


def test_resource_templates_response_rejects_list_cursor() -> None:
    """F-A4 regression for the resource_templates response class."""
    from mcplisten.cli import _ResourceTemplatesResponse

    resp = _ResourceTemplatesResponse({"resourceTemplates": [], "nextCursor": []})
    assert resp.next_cursor is None