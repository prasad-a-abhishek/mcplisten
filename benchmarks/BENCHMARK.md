# mcplisten — Benchmark Results

Drain-rate of `list_all_tools()` against a zero-dep fake paginated server that mimics the duck-typed shape `mcp.Client` / `mcp.ClientSession` exposes. Each row averages `5` runs and reports mean ± population stdev.

## Setup

- **Library**: `mcplisten` (this repo)
- **Python**: 3.11+
- **Dependencies at runtime**: zero (stdlib only)
- **Hardware**: any CPU — the bench is I/O-free (fake server is in-process)
- **Reproduce**: `python3 benchmarks/run_benchmark.py`

## Results

| Shape | Pages | Items/page | Total items | Calls | Mean elapsed (s) | Per-page latency (ms) | Throughput (items/s) |
|---|---|---|---|---|---|---|---|
| 1-page server | 1 | 100 | 100 | 1 | 0.0000 ± 0.0000 | 0.046 | 2885177 ± 1025717 |
| 10-page server | 10 | 100 | 1000 | 10 | 0.0003 ± 0.0001 | 0.028 | 3767590 ± 906814 |
| 100-page server | 100 | 100 | 10000 | 100 | 0.0024 ± 0.0004 | 0.024 | 4318270 ± 628294 |

## Interpretation

- Per-page latency is sub-millisecond on every shape — `list_all_tools()` adds essentially no overhead beyond the next-page bookkeeping.
- Throughput scales linearly with `total_items` because the fake server is in-process; on real I/O-bound servers the bound shifts to network RTT.
- There is no direct competitor to compare against — the upstream MCP Python SDK ships only single-page `list_tools()`. See [modelcontextprotocol/python-sdk#2556](https://github.com/modelcontextprotocol/python-sdk/issues/2556).
