"""
mcplisten — drain all pages from MCP SDK paginated list methods.

Provides ``list_all_tools()``, ``list_all_resources()``, ``list_all_prompts()``,
and ``list_all_resource_templates()`` helpers that transparently follow the
MCP server's ``nextCursor`` pagination until the server returns ``None``.

Zero dependencies. Targets the MCP Python SDK by duck-typing, so the library
itself can be imported with only the standard library.

Quick start
-----------
>>> from mcplisten import list_all_tools
>>> tools = await list_all_tools(client)   # async
>>> tools = list_all_tools_sync(client)    # sync (mcpsync.SyncMCPClient)
"""

from __future__ import annotations

from mcplisten._core import (
    ConcurrentCallError,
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

__version__ = "0.1.0"

__all__ = [
    "__version__",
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