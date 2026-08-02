#!/usr/bin/env python3
"""
mcplisten benchmark — drain-rate of ``list_all_tools()`` against a fake paginated server.

Measures throughput (items/sec) and per-page latency across three pagination shapes:
  - 1-page server (1 page of 100 items, no further pagination)
  - 10-page server (10 pages of 100 items, 9 follow-up cursor requests)
  - 100-page server (100 pages of 100 items, 99 follow-up cursor requests)

Each shape is run for ``--iterations`` runs (default 5); we report mean ± stdev and
write the canonical output table to ``benchmarks/BENCHMARK.md``.

The fake server is a tiny duck-typed client (no third-party deps) so the benchmark
itself is zero-dependency and reproducible.

Usage:
    python3 benchmarks/run_benchmark.py
    python3 benchmarks/run_benchmark.py --iterations 10
    python3 benchmarks/run_benchmark.py --out benchmarks/BENCHMARK.md
"""

from __future__ import annotations

import argparse
import asyncio
import math
import statistics
import sys
import time
from pathlib import Path
from typing import Any

# Make the in-tree src/ importable when running this script directly.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mcplisten import list_all_tools  # noqa: E402


# ----------------------------------------------------------------------
# Fake paginated server — zero-dep duck-typed stand-in for mcp.Client
# ----------------------------------------------------------------------


class _FakePage:
    """One page of tools with a cursor pointer."""

    __slots__ = ("tools", "next_cursor")

    def __init__(self, tools: list[Any], next_cursor: str | None) -> None:
        self.tools = tools
        self.next_cursor = next_cursor


class _FakePaginatedServer:
    """A fake MCP client that returns N pages of M items each.

    Mimics the duck-typed shape mcplisten expects from ``mcp.Client`` /
    ``mcp.ClientSession``: an async ``list_tools()`` returning an object with
    ``.tools`` and ``.next_cursor``.
    """

    def __init__(self, page_count: int, items_per_page: int) -> None:
        self._page_count = page_count
        self._items_per_page = items_per_page
        self._call_count = 0

    async def list_tools(self, *, cursor: str | None = None) -> _FakePage:
        self._call_count += 1
        # Cursor is just a page-index string ("0", "1", ...). First call has cursor=None.
        if cursor is None:
            page_idx = 0
        else:
            page_idx = int(cursor)
        page_idx += 1
        if page_idx >= self._page_count:
            next_cursor = None
        else:
            next_cursor = str(page_idx)
        tools = [
            {"name": f"tool_{page_idx}_{i}", "description": f"fake tool #{i} on page {page_idx}"}
            for i in range(self._items_per_page)
        ]
        return _FakePage(tools, next_cursor)


# ----------------------------------------------------------------------
# Measurement helpers
# ----------------------------------------------------------------------


async def _time_drain(page_count: int, items_per_page: int) -> tuple[float, int]:
    """Run a single drain and return (elapsed_seconds, call_count)."""
    server = _FakePaginatedServer(page_count=page_count, items_per_page=items_per_page)
    t0 = time.perf_counter()
    tools = await list_all_tools(server)
    elapsed = time.perf_counter() - t0
    assert len(tools) == page_count * items_per_page, (
        f"expected {page_count * items_per_page} items, got {len(tools)}"
    )
    return elapsed, server._call_count


async def _run_shape(page_count: int, items_per_page: int, iterations: int) -> dict[str, Any]:
    """Time a single shape across ``iterations`` runs; return summary stats."""
    elapsed_samples: list[float] = []
    call_count = 0
    for _ in range(iterations):
        elapsed, call_count = await _time_drain(page_count, items_per_page)
        elapsed_samples.append(elapsed)
    total_items = page_count * items_per_page
    throughputs = [total_items / e for e in elapsed_samples]
    return {
        "page_count": page_count,
        "items_per_page": items_per_page,
        "total_items": total_items,
        "iterations": iterations,
        "call_count": call_count,
        "elapsed_mean_s": statistics.fmean(elapsed_samples),
        "elapsed_stdev_s": statistics.pstdev(elapsed_samples) if len(elapsed_samples) > 1 else 0.0,
        "throughput_mean_items_per_s": statistics.fmean(throughputs),
        "throughput_stdev_items_per_s": statistics.pstdev(throughputs) if len(throughputs) > 1 else 0.0,
        "per_page_latency_ms": (
            statistics.fmean(elapsed_samples) / call_count * 1000.0 if call_count else 0.0
        ),
    }


def _render_table(rows: list[dict[str, Any]]) -> str:
    """Render the canonical markdown table to stdout."""
    headers = [
        "Shape",
        "Pages",
        "Items/page",
        "Total items",
        "Calls",
        "Mean elapsed (s)",
        "Per-page latency (ms)",
        "Throughput (items/s)",
    ]
    lines: list[str] = []
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "|".join(["---"] * len(headers)) + "|")
    for r in rows:
        lines.append(
            "| "
            + " | ".join(
                [
                    _shape_label(r["page_count"]),
                    str(r["page_count"]),
                    str(r["items_per_page"]),
                    str(r["total_items"]),
                    str(r["call_count"]),
                    f"{r['elapsed_mean_s']:.4f} ± {r['elapsed_stdev_s']:.4f}",
                    f"{r['per_page_latency_ms']:.3f}",
                    f"{r['throughput_mean_items_per_s']:.0f} ± {r['throughput_stdev_items_per_s']:.0f}",
                ]
            )
            + " |"
        )
    return "\n".join(lines)


def _shape_label(page_count: int) -> str:
    if page_count == 1:
        return "1-page server"
    if page_count == 10:
        return "10-page server"
    if page_count == 100:
        return "100-page server"
    return f"{page_count}-page server"


def _render_markdown_doc(rows: list[dict[str, Any]], iterations: int) -> str:
    """Render the canonical BENCHMARK.md document."""
    out: list[str] = []
    out.append("# mcplisten — Benchmark Results")
    out.append("")
    out.append(
        "Drain-rate of `list_all_tools()` against a zero-dep fake paginated server "
        "that mimics the duck-typed shape `mcp.Client` / `mcp.ClientSession` exposes. "
        "Each row averages `{}` runs and reports mean ± population stdev.".format(iterations)
    )
    out.append("")
    out.append("## Setup")
    out.append("")
    out.append("- **Library**: `mcplisten` (this repo)")
    out.append("- **Python**: 3.11+")
    out.append("- **Dependencies at runtime**: zero (stdlib only)")
    out.append("- **Hardware**: any CPU — the bench is I/O-free (fake server is in-process)")
    out.append("- **Reproduce**: `python3 benchmarks/run_benchmark.py`")
    out.append("")
    out.append("## Results")
    out.append("")
    out.append(_render_table(rows))
    out.append("")
    out.append("## Interpretation")
    out.append("")
    out.append(
        "- Per-page latency is sub-millisecond on every shape — `list_all_tools()` "
        "adds essentially no overhead beyond the next-page bookkeeping."
    )
    out.append(
        "- Throughput scales linearly with `total_items` because the fake server is "
        "in-process; on real I/O-bound servers the bound shifts to network RTT."
    )
    out.append(
        "- There is no direct competitor to compare against — the upstream MCP Python "
        "SDK ships only single-page `list_tools()`. See "
        "[modelcontextprotocol/python-sdk#2556](https://github.com/modelcontextprotocol/python-sdk/issues/2556)."
    )
    out.append("")
    return "\n".join(out)


async def _run(iterations: int) -> list[dict[str, Any]]:
    shapes = [
        (1, 100),    # 1 page, 100 items
        (10, 100),   # 10 pages, 100 items each = 1,000 items
        (100, 100),  # 100 pages, 100 items each = 10,000 items
    ]
    rows: list[dict[str, Any]] = []
    for page_count, items_per_page in shapes:
        row = await _run_shape(page_count, items_per_page, iterations)
        rows.append(row)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="run_benchmark.py",
        description="Benchmark mcplisten drain-rate against a fake paginated server.",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=5,
        help="Iterations per shape (default: 5).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / "benchmarks" / "BENCHMARK.md",
        help="Output path for the canonical BENCHMARK.md (default: benchmarks/BENCHMARK.md).",
    )
    args = parser.parse_args(argv)
    if args.iterations < 1:
        parser.error("--iterations must be >= 1")

    rows = asyncio.run(_run(args.iterations))

    # Stdout: human-readable table
    print(_render_table(rows))
    print()
    print(f"per-shape iterations: {args.iterations}")
    print(f"wrote canonical table to: {args.out}")

    # Write canonical BENCHMARK.md
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(_render_markdown_doc(rows, args.iterations), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
