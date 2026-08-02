# mcplisten — Specification (cycle 18)

## Problem

Python developers using the MCP Python SDK's `Client.list_tools()` (and equivalent `list_resources`, `list_prompts`, `list_resource_templates`) only receive the **first page** of results when a server paginates its responses. The underlying `ClientSession.list_tools(cursor=...)` accepts a cursor parameter but requires callers to manually loop across pages. MCP gateways, Claude Code, Cursor, and the Inspector CLI all shipped with this single-page limitation — silently losing tools when servers register more tools than fit in one page (a common scenario for enterprise gateways with 50–200+ tools). The fix is additive: a helper that drains all pages and returns a flat list.

## Evidence of need

1. **GitHub issue `modelcontextprotocol/python-sdk#2556`** — "Add `list_all_*` helpers to drain pagination." Explicit feature request proposing `list_all_tools()`, `list_all_resources()`, `list_all_prompts()`, and `list_all_resource_templates()` methods. The issue documents that Claude Code, Cursor, and the Inspector CLI all silently drop paginated tools. Fetched 2026-08-02, HTTP 200, open since 2026-05-08.
   https://github.com/modelcontextprotocol/python-sdk/issues/2556

2. **GitHub issue `anthropics/claude-code#39586`** — Downstream Claude Code bug filed against the same pagination-loss behavior. Fetched 2026-08-02, HTTP 200, open since 2026-03-26.
   https://github.com/anthropics/claude-code/issues/39586

3. **GitHub issue `modelcontextprotocol/python-sdk#309`** — "Synchronous Python Client." 15 reactions, 8 comments. While the sync client was the subject, the discussion thread also surfaced pagination and multi-session management as secondary pain points in the async SDK. The issue was later addressed in the repo-factory cycle_17 mcpsync. Fetched 2026-08-02, HTTP 200.
   https://github.com/modelcontextprotocol/python-sdk/issues/309

Three independent signals: an explicit SDK feature request with proposed API and root-cause analysis, a downstream client bug, and a related multi-client issue confirming the pattern.

## Proposed solution

`mcplisten` is a zero-dependency Python 3.11+ library that provides `list_all_tools()`, `list_all_resources()`, `list_all_prompts()`, and `list_all_resource_templates()` helpers that drain all pages from the MCP SDK's paginated `list_*` methods. It works with both the async `Client`/`ClientSession` and the synchronous `SyncMCPClient` (from mcpsync, cycle_17).

```python
from mcplisten import list_all_tools

# Async usage (with MCP SDK Client)
from mcp import Client
async with Client(server_params) as client:
    tools = await list_all_tools(client)  # drains all pages
    print(f"Got {len(tools)} tools from {len(client._sessions)} sessions")

# Works with ClientSessionGroup too (multi-server aggregation)
from mcp import ClientSessionGroup
group = ClientSessionGroup([server1, server2])
tools = await list_all_tools(group)  # drains all pages from all servers
```

```python
# Also works with SyncMCPClient (mcpsync)
from mcpsync import SyncMCPClient
from mcplisten import list_all_tools_sync

params = StdioServerParameters(command="python", args=["-m", "my_server"])
with SyncMCPClient(params) as client:
    tools = list_all_tools_sync(client)  # synchronous version
```

```python
# CLI — list all tools from a stdio server
$ mcplisten list-tools -- python -m my_mcp_server
$ mcplisten list-resources -- python -m my_mcp_server
$ mcplisten list-prompts -- python -m my_mcp_server

# CLI — verbose output with counts
$ mcplisten list-tools --verbose -- python -m my_mcp_server
```

The library provides both async (`list_all_tools(client)`) and sync (`list_all_tools_sync(client)`) forms, plus a `list_all()` generic that inspects the method name.

## Target user

Python developers using the MCP Python SDK who need to retrieve the complete tool/resource/prompt inventory from servers that may return paginated responses — particularly MCP gateway developers, multi-server aggregators, and tooling that audits MCP server capabilities.

## Repo metadata
- language: python
- name: mcplisten
- pypi_name: mcplisten
- npm_name: N/A
- one-line description: Drain all pages from MCP SDK paginated list methods — get every tool, resource, and prompt without cursor management
- deps: []
- types: full type stubs (.pyi); Python 3.11+ type hints throughout
- scope: library + cli
- size budget: ≤500 LOC + tests

## Acceptance criteria (testable)
1. `test_list_all_tools_single_page` — when server returns one page, returns all tools without extra requests
2. `test_list_all_tools_multi_page` — when server returns paginated results (cursor in response), makes follow-up requests until cursor is null
3. `test_list_all_tools_returns_flat_list` — tools from multiple pages are merged into a single flat list
4. `test_list_all_tools_empty_server` — server returning zero tools returns `[]` without error
5. `test_list_all_resources_single_page` — drains all resource pages into a flat list
6. `test_list_all_resources_multi_page` — handles paginated resources
7. `test_list_all_prompts_single_page` — drains all prompt pages into a flat list
8. `test_list_all_prompts_multi_page` — handles paginated prompts
9. `test_list_all_resource_templates` — drains `list_resource_templates` with pagination
10. `test_list_all_generic` — `list_all(client, "tools")` calls the correct method and returns tools
11. `test_sync_list_all_tools` — `list_all_tools_sync(client)` drains and returns tools synchronously
12. `test_sync_list_all_resources` — `list_all_resources_sync(client)` drains resources synchronously
13. `test_cli_list_tools` — `mcplisten list-tools -- python -m server` exits 0 and prints JSON tool list
14. `test_cli_list_resources` — `mcplisten list-resources -- python -m server` exits 0
15. `test_cli_list_prompts` — `mcplisten list-prompts -- python -m server` exits 0
16. `test_cli_verbose` — `mcplisten list-tools --verbose` includes per-server tool counts
17. `test_cli_help` — `mcplisten --help` exits 0
18. `test_zero_dependency` — `import mcplisten` succeeds with no third-party imports outside stdlib
19. `test_empty_session_group` — `list_all_tools(ClientSessionGroup([]))` returns `[]` without calling any server
20. `test_multiple_servers_in_group` — `list_all_tools(group)` aggregates tools from multiple servers in the group
21. `test_cursor_none_terminates` — when a page returns `cursor: null`, the drain loop terminates without a follow-up request
22. `test_concurrent_calls_not_supported` — simultaneous `list_all_tools` calls on the same client raise `RuntimeError` with a clear message directing users to use separate client instances

## Out of scope
- Changing the underlying MCP SDK's pagination mechanism — this library wraps, not replaces
- Server-side pagination implementation — only client-side drain helpers
- Authentication — passes through to the underlying client/session
- Streaming (async generator) variants — memory-constrained streaming is a separate future feature
- Tool/result caching — not in this release
- `ClientSessionGroup` multi-server drain behavior change (may be addressed separately per issue #2556 scope note)

## Competitive landscape

- **No direct competitor.** The MCP Python SDK has no `list_all_*` helpers (issue #2556 open since 2026-05-08 with no resolution). Developers must either accept single-page results or hand-roll their own drain loops.
- The `mcp-list` PyPI package (0.1.0) is unrelated — it provides MCP server installation from PyPI, not pagination draining.
- MCP gateway projects (e.g., AWS Bedrock AgentCore Gateway) that need full tool inventories currently implement private drain loops, which are version-dependent and break when the SDK changes.

## Risk callouts

- MCP SDK version sensitivity — the drain loop calls `client.list_tools(cursor=...)` or `session.list_tools(cursor=...)`. If the SDK changes its pagination API (method signature or cursor field location), this library will break. Tests must pin against a known SDK version.
- `ClientSessionGroup` behavior — the group aggregates tools from multiple servers but the issue author notes this deserves its own discussion. This library aggregates by collecting from each server sequentially; no parallelization.
- Cursor timing — if a server adds a tool between page 1 and page 2 of a drain, the caller may see duplicates. This is consistent with the SDK's at-most-once semantics and is out of scope for this library.
