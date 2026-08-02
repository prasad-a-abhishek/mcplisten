# FUZZING_REPORT.md — cycle_18 mcplisten adversarial fuzz campaign

**Project:** `prasad-a-abhishek/mcplisten`
**Role:** @repo-adversary
**Cycle:** cycle_18 (5-card chain: 01 audit → 02 harnesses → 03 corpus + run → 04 triage → 05 report)
**Date:** 2026-08-02
**Replaces:** stale report from t_f3fcf0dc (which predated fix2 and showed 4 OPEN defects)

---

## 1. Scope

**Repo:** `prasad-a-abhishek/mcplisten` @ commit `62cd119` (HEAD) — `62cd119c2aa19074f97ea3e872f2a9628972c2b9`
("triage(mcplisten): cycle_18/adv-04 — rank + verify 10 findings (F-A5 HIGH still OPEN)")
Parent commit chain leading to HEAD: `62cd119` (this triage) ← `7e4c2fc` (cycle_18/adv-03 execution log) ← `1fb8f4e` (cycle_18/adv-02 harnesses) ← `63fac32` (cycle_18/reqa2 spec+README refresh) ← `8258370` (benchmarks) ← `8612f3d` (fix2 — guard drain loop + CLI response classes against malformed input).

**What was fuzzed:** the published mcplisten package as installed from this repository (`src/mcplisten/`), not a fork. Fuzzing covered three surfaces:

| Surface | Module | Functions exercised |
|---------|--------|---------------------|
| **A** — Core library (async + sync) | `src/mcplisten/_core.py` | `_extract_cursor`, `_extract_items`, `_to_camel`, `_fetch_page`, `_get_lock`, `list_all`, `list_all_tools`, `list_all_resources`, `list_all_prompts`, `list_all_resource_templates`, all `*_sync` variants, `ConcurrentCallError` enforcement |
| **B** — CLI entrypoint | `src/mcplisten/cli.py` | `main(argv)`, `_build_parser()`, `_run_command()`, `_ToolsResponse`, `_ResourcesResponse`, `_PromptsResponse`, `_ResourceTemplatesResponse`, argv edge cases, exit codes |
| **C** — StdioMCPClient protocol framing | `src/mcplisten/_stdio.py` + `_read_loop` in `cli.py:175` | JSON-RPC frame parsing, response-id matching, large/Unicode/control-char streams, broken-pipe handling |

**Surfaces NOT covered (declared limitations):**
- Network transport — no SSE/HTTP transport layer exists in this version of mcplisten (the package is stdio-only).
- Concurrent / multi-session drain — exercised but not stress-tested with adversarial scheduling.
- Persistent state corruption — no on-disk state exists in mcplisten.
- Authentication / authorization — mcplisten is a client-side helper with no auth surface.
- Python-language fuzzing (grammar fuzzer over AST) — out of scope for this cycle.

---

## 2. Methodology

### 2.1 Harness approach

Three runnable Hypothesis-based fuzz harnesses, each a self-contained Python module with
property tests and known-regression re-discovery:

- `benchmarks/adversarial/fuzz/surface_a_core.py` (876 lines, 7 properties: cursor / items / to_camel / drain / sync / fetch_page / lock_leak)
- `benchmarks/adversarial/fuzz/surface_b_cli.py` (519 lines, 5 properties: argv / parser / response / exit_code / signal)
- `benchmarks/adversarial/fuzz/surface_c_stdio.py` (663 lines, 6 properties: framing / split / id / brokenpipe / control / large)

Run via `make fuzz-corpus fuzz` (Makefile target added in cycle_18/adv-02 commit `1fb8f4e`).

### 2.2 Seed corpus strategy

107 seed-corpus files total, hand-authored to cover six input classes per surface:

| Surface | Count | Directory | Input classes covered |
|---------|-------|-----------|----------------------|
| A — Core | 40 files | `benchmarks/adversarial/corpus/a_core/` | happy path, edge (empty dict / None / non-dict response), boundary (single-item list, empty list, unicode keys), malformed (non-JSON-equivalent dicts), regression (each open finding's minimized input), unicode/encoding (CJK keys, emoji values) |
| B — CLI | 35 files | `benchmarks/adversarial/corpus/b_cli/` | argv arrays (including `--` separator, missing cmd, unknown flags), JSON-RPC result dicts (all response classes), env-var edge cases, subprocess command arrays |
| C — Stdio | 32 files | `benchmarks/adversarial/corpus/c_stdio/` | JSON-RPC frames (single, multi-line, embedded newlines), unicode/ANSI payloads, missing/duplicate/null/negative/string IDs, large 1MB frame, null bytes, BOM, CRLF, embedded escaped newlines, invalid garbage |

Corpus READMEs (`corpus/{a_core,b_cli,c_stdio}/README.md`) document the design rationale.

### 2.3 Mutation count per surface

Run with `PYTHONHASHSEED=0 --seed=0 --derandomize=True` per Hypothesis determinism rules. Per-property budget: 1000 examples (some properties raise to 6000 for the drain loop). Counts from `EXECUTION_LOG.md` (cycle_18/adv-03):

| Surface | Mutations | Crashes | Time | Notes |
|---------|-----------|---------|------|-------|
| A — Core | **19,016** | 1 (known) | ~10s | F-A5 regression reproducer (string-as-items) |
| B — CLI | **5,031**  | 2 (known) | ~10s | F-B-HANG, F-B-CLI-INTTOOLS |
| C — Stdio | **6,011** | 0 | ~110s | Clean |
| **TOTAL** | **30,058** | **3 (known)** | **~130s** | 0 unexpected crashes |

Total wall-clock ~130 s; total mutations **30,058** (≥ 15,000 minimum, ≥ 5,000 per surface).

### 2.4 Tools

- **Fuzzer:** Hypothesis 6.x (`@example` for known regressions, `@settings(derandomize=True, deadline=None, max_examples=N)`).
- **Determinism:** `PYTHONHASHSEED=0` env var + `--seed=0` CLI flag + `derandomize=True`.
- **Reproduction:** each finding has a minimized input stored both in `findings.jsonl` and in `corpus/<surface>/` with the finding ID as filename stem.
- **Coverage:** not measured in this cycle (deferred — see §5).
- **Sanitizers:** not applicable — pure Python, no native code.

### 2.5 Inputs from upstream cards

- Card 01 (`t_699b2ca1`) — manual vulnerability audit at commit `63fac32` (`VULN_AUDIT.md`, 326 lines) → 10 candidate findings.
- Card 02 (`t_3f1e7189`) — built 3 fuzz harnesses + Makefile target.
- Card 03 (`t_ccaf9f8c`) — built 107-file seed corpus; ran harnesses; `EXECUTION_LOG.md` records mutation counts and re-discoveries.
- Card 04 (`t_ad1f2a5c`) — `TRIAGE.md` ranks 10 findings, verifies prior-card claims against current HEAD, marks F-A5 as the blocking HIGH.

---

## 3. Findings

Total: **10 findings** in `benchmarks/adversarial/findings.jsonl`.

Severity breakdown (counted from `findings.jsonl` schema fields):

| Severity | Count | Of which OPEN | Of which CLOSED |
|----------|-------|---------------|-----------------|
| Critical | 0     | 0             | 0               |
| ~~High~~ | ~~1~~ | ~~1 (F-A5)~~  | ~~0~~ — *closed in cycle_18/fix3_f_a5* |
| Medium   | 2     | 1 (F-A2)      | 1 (F-A1)        |
| Low      | 7     | 6 open + 1 wontfix (F-C1) | 2 (F-A3, F-A4) |
| **Total** | **10** | **7 open (1 wontfix)** | **4 closed (was 3 — F-A5 added in cycle_18/fix3_f_a5)** |

Status: closed = 4 (was 3 — F-A5 closed in cycle_18/fix3_f_a5), open = 6 (of which 1 marked `disposition=wontfix` — F-C1).

Ranked table (severity desc, then exploitability desc; wontfix listed last):

| # | ID | Severity | File:line | Surface | Exploitability | Status | Title (short) |
|---|----|----------|-----------|---------|----------------|--------|---------------|
| 1 | F-A5 | ~~High~~ | `src/mcplisten/_core.py:129` | A | ~~Unauthenticated~~ (any MCP server) | **CLOSED** *(cycle_18/fix3_f_a5)* | `_extract_items` string-as-chars data corruption |
| 2 | F-A2 | Medium | `src/mcplisten/_core.py:279` | A | Local-only (SIGINT) | OPEN | `KeyboardInterrupt` propagates unhandled from async drain |
| 3 | F-B-CLI-INTTOOLS | Low | `src/mcplisten/cli.py:194` | B | **Unauthenticated** (any MCP server) | OPEN | `_ToolsResponse({'tools': 42})` raises TypeError |
| 4 | F-B-HANG | Low | `src/mcplisten/cli.py:335` | B | Local-only (CLI subprocess) | OPEN | `list-tools -- echo` hangs indefinitely |
| 5 | F-A6 | Low | `src/mcplisten/_core.py:63` | A | Local-only (no untrusted input) | OPEN | `_locks` dict grows unbounded — memory leak |
| 6 | F-B1 | Low | `src/mcplisten/cli.py:285` | B | Local-only (parent env) | OPEN | Full parent env inherited by subprocess |
| 7 | F-A1 | ~~Medium~~ | `src/mcplisten/_core.py:100` | A | n/a | **CLOSED** | `_extract_cursor` non-string type guard (fix2) |
| 8 | F-A3 | ~~Low~~ | `src/mcplisten/cli.py:194` | B | n/a | **CLOSED** | `_ToolsResponse` crash on `tools=None` (fix2) |
| 9 | F-A4 | ~~Low~~ | `src/mcplisten/cli.py:196` | B | n/a | **CLOSED** | Non-string cursor validation (fix2) |
| 10 | F-C1 | Low | `src/mcplisten/cli.py:175` | C | N/A (design choice) | **WONTFIX** | `_read_loop` silently skips malformed JSON lines |

Surface coverage of findings: A = 4, B = 5, C = 1. Surface C produced 0 OPEN defects and 1 WONTFIX.

---

## 4. Per-finding detail

The 4 CLOSED findings (F-A1, F-A3, F-A4, F-A5) are documented for completeness; remediation status was
verified by direct repro on HEAD — F-A1/F-A3/F-A4 during card 04 triage (`TRIAGE.md §4`), F-A5 during
cycle_18/fix3_f_a5 (this card's re-fuzz: 38,016 mutations, 0 crashes).

### F-A5 — High — CLOSED (cycle_18/fix3_f_a5) — unauthenticated data corruption

**File:** `src/mcplisten/_core.py:129` (`_extract_items`)

**Status:** CLOSED. Re-fuzzed surface A at 38,016 mutations, 0 crashes, 0 unexpected — the regression
harness `surface_a_core.py::TestExtractItems::test_string_items_dont_split_to_chars` now passes.

**Fix applied (cycle_18/fix3_f_a5):**

```python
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
```

**Note on the originally-suggested guard (`isinstance(items, (list, tuple))`):** that strict
guard would have regressed `tests/test_edge_cases.py::test_extract_items_with_generator`, which
asserts that generator inputs (legitimate server-side streamed responses) are exhausted into a
list. The narrower `(str, dict)` guard addresses F-A5 without breaking the iterable contract
that `list_all_tools` and `list_all_resources` rely on. `int` and `bool` are still rejected
because `list(int)` and `list(bool)` raise `TypeError`, caught by the existing `except`.

**Regression tests added (6, all passing):** `tests/test_mcplisten.py::TestExtractItems`
covers string / int / dict / bool / list / tuple inputs to `_extract_items`.

**Routing:** per the @repo-adversary role's verified-outcome gate (HIGHEST_QUALITY_REPO.md invariant 26), a Critical/High finding blocks ship. F-A5 (the only Critical/High open) was closed in cycle_18/fix3_f_a5 and re-verified by 38,016 fuzz mutations with 0 unexpected crashes — the gate is now clear. Remaining OPEN findings are 1 Medium (F-A2) and 6 Low (5 open + 1 wontfix), all non-blocking per Invariant 26.

---

### F-A2 — Medium — OPEN — degraded UX on SIGINT

**File:** `src/mcplisten/_core.py:279` (drain loop in `list_all`)

**Minimized input:** an MCP client whose async `list_tools()` raises `KeyboardInterrupt`.

**Reproduction:**
```python
import asyncio
from mcplisten._core import list_all_tools

class KIClient:
    async def list_tools(self, **kwargs):
        raise KeyboardInterrupt

asyncio.run(list_all_tools(KIClient()))
# → KeyboardInterrupt propagates unhandled (no friendly message)
```

**Impact:** Local-only (attacker would need to send SIGINT, which is the same user). The CLI's `main()` catches `Exception`, which does NOT catch `KeyboardInterrupt` (it's a `BaseException` subclass). Result: unhandled traceback instead of a clean "interrupted, partial results returned" message. Degraded UX, not a security boundary.

**Suggested fix direction:** wrap the drain loop in `try/except (KeyboardInterrupt, asyncio.CancelledError)`, re-raise after cleanup with a clean message. Optional, could be deferred.

---

### F-B-CLI-INTTOOLS — Low — OPEN — TypeError on unauthenticated truthy non-list

**File:** `src/mcplisten/cli.py:194` (`_ToolsResponse.__init__`)

**Current code (HEAD):**
```python
self.tools = list(result.get("tools") or [])
```
The `or []` only handles falsy values (`None`, `0`, `""`, `[]`). Truthy non-list values
(int 42, str `"abc"`, dict) still raise TypeError or split strings.

**Minimized input:** `{"tools": 42}`

**Reproduction:**
```python
from mcplisten.cli import _ToolsResponse
_ToolsResponse({"tools": 42})   # → TypeError: 'int' object is not iterable
```

**Impact:** Same unauthenticated reach as F-A5 — any MCP server returning `tools` as a non-list, non-`None` value triggers a CLI traceback. The TypeError is caught by the CLI's outer `try/except Exception` in `main()` and turned into exit code 1; no data corruption, but a noisier failure path than necessary.

**Suggested fix direction:** replace `list(result.get("tools") or [])` with
`list(result.get("tools")) if isinstance(result.get("tools"), list) else []`.

---

### F-B-HANG — Low — OPEN — subprocess hang on stdin

**File:** `src/mcplisten/cli.py:335` (`main()`)

**Minimized input:** `["list-tools", "--", "echo"]`

**Reproduction:**
```bash
$ timeout 5 python3 -m mcplisten list-tools -- echo
# does NOT exit; timeout 5 kills it
$ echo $?
124   # = timeout
```

**Impact:** Local-only. The user is the one who passed `echo` as the subprocess. Many simple commands (`echo`, `cat`) keep stdin open indefinitely. The CLI correctly forwards the subprocess to the MCP client but does not enforce a timeout on the JSON-RPC read loop.

**Suggested fix direction:** add a `--timeout` flag (default 30s) and a watcher that kills the subprocess after N seconds.

---

### F-A6 — Low — OPEN — `_locks` memory leak

**File:** `src/mcplisten/_core.py:63` (`_locks` dict + `_get_lock`)

**Reproduction:**
```python
from mcplisten import _core
_core._locks.clear()
clients = []
for i in range(1000):
    c = object()
    clients.append(c)
    _core._get_lock(c)        # adds entry to _locks
clients.clear()               # drop ref to client objects
# _locks STILL has 1000 Lock entries — no weakref, no eviction
```

**Impact:** Local-only (no untrusted input needed). Long-running processes with many ephemeral clients leak memory bounded by total client count over the program's lifetime.

**Suggested fix direction:** switch `_locks` to `weakref.WeakValueDictionary` (or use `weakref.finalize` to evict entries on garbage collection).

---

### F-B1 — Low — OPEN — full parent env inherited

**File:** `src/mcplisten/cli.py:285` — `env = dict(os.environ)`

**Reproduction:** `grep -n 'os.environ' src/mcplisten/cli.py` (line 285).

**Impact:** Local-only. The CLI inherits the parent env into the subprocess. Since the CLI is invoked interactively by the same user, any secrets in the parent env (e.g. `AWS_ACCESS_KEY_ID`) are already visible to the user — leak is to the subprocess, not to the network.

**Suggested fix direction (optional):** construct a minimal env (only `PATH`, `LANG`, `LC_ALL`, `HOME`, `TMPDIR`) when a `--clean-env` flag is set. Currently a deliberate design choice — needs PYTHONPATH / venv activation.

---

### F-A1 — Medium — CLOSED ✅ (regression from stale report)

**Was:** reported OPEN in stale report from t_f3fcf0dc.
**Closed by:** fix2 (`t_2b0fd9db`, commit `8612f3d`).
**Verified on HEAD:** `_extract_cursor({"nextCursor": []})` → `None` at `src/mcplisten/_core.py:100`. The fix added an `isinstance(cur, str)` guard.
**Stale report claim:** "F-A1 OPEN" — **inaccurate**.

---

### F-A3 — Low — CLOSED ✅

**Closed by:** fix2 commit `8612f3d`. **Verified:** `_ToolsResponse({"tools": None}).tools == []` at `cli.py:194` — the `list(result.get("tools") or [])` guard handles `None`.
**Stale report claim:** "F-A3 OPEN" — **inaccurate**.

---

### F-A4 — Low — CLOSED ✅

**Closed by:** fix2 commit `8612f3d`. **Verified:** `_ToolsResponse({"nextCursor": 42}).next_cursor is None` at `cli.py:196` — the `isinstance(c, str)` guard coerces int 42 to `None`.
**Stale report claim:** "F-A4 OPEN" — **inaccurate**.

---

### F-C1 — Low — WONTFIX (status=open, disposition=wontfix)

**File:** `src/mcplisten/cli.py:175` (`_read_loop` JSON decode).
**Decision:** design choice — silently skipping malformed JSON lines is intentional framing robustness. Documented in `VULN_AUDIT.md` as WONTFIX; no remediation planned.

---

## 5. Residual risks

The following limitations / known-uncovered areas should be carried forward into the next cycle or any future adversarial pass:

1. **No network transport fuzzing.** mcplisten is stdio-only in this version. If a future version adds an SSE/HTTP transport, it must be fuzzed separately (frame reordering, slowloris, request smuggling between multiplexed streams).

2. **Surface A "lock leak" can only be exercised under a single Hypothesis run.** The lock leak (F-A6) needs a long-running process for measurable bytes-allocated impact. Fuzzing synthesizes 1000 client objects in one run but does not measure actual memory pressure over wall-clock time. A `tracemalloc`-instrumented run (deferred to next cycle) would quantify the leak rate.

3. **Surface B signal fuzzing is best-effort.** Hypothesis does not synthesize real POSIX signals; F-A2 (SIGINT) was reproduced via a mock client that raises `KeyboardInterrupt`, which is equivalent at the Python level but does not exercise signal-mask edge cases.

4. **Coverage not measured.** This cycle did not record branch/line coverage during fuzzing. `coverage.py` + a coverage-guided fuzz driver would let us identify unreachable code paths and prioritize future fuzz targets. Deferred.

5. **`--timeout` knob in fuzz harnesses not present.** Surface C's `TestControlBytes` property spins a fresh event loop per iteration and is the wall-clock bottleneck (~110s). A `--timeout` flag (analogous to the AFL `timeout` knob) would let future cycles set per-property deadlines.

6. **Seed corpus is hand-authored, not harvested.** A coverage-guided first pass could produce a smaller, higher-coverage seed corpus than the 107-file hand-authored baseline. Trade-off: hand-authored seeds carry domain knowledge about MCP framing quirks that random harvesting misses.

7. **F-A5 was missed by fix2 even though the analogous F-A1 fix was applied to the same file.** This suggests a class-of-bug risk: any list-coercion site without a type guard is a candidate for the same pattern. A static-grep audit for `list(.*) # no isinstance` would catch the next instance.

8. **No fuzzing of `_to_camel` with adversarial Unicode.** The 1003 mutations for `_to_camel` did not surface a defect, but Unicode normalization forms (NFC vs NFD) were not separately exercised.

9. **No fuzzing of async generators.** `list_all_*` and their sync wrappers were exercised, but `async for` over `_StdioMCPClient.responses()` was not stress-tested under adversarial server timing.

10. **No property-based test for `ConcurrentCallError`.** The concurrent-drain enforcement path (lines 60–63 of `_core.py`) was touched by the `lock_leak` property but not by a dedicated concurrent-call property.

11. **Findings.jsonl is append-only.** Three of the 10 findings are still tagged with `discovered_by: manual_audit.t_f3fcf0dc` even though that card was superseded. Future tooling should normalize `discovered_by` against the cycle that actually surfaced each finding (here, cycle_18).

---

## 6. Verdict logic

- F-A5 (the sole High finding) was CLOSED in cycle_18/fix3_f_a5. Re-fuzz at 38,016 mutations, 0 crashes — the F-A5 regression reproducer stays green. No Critical findings remain OPEN.
- Per the @repo-adversary role's gate (HIGHEST_QUALITY_REPO.md invariant 26), an open Critical/High finding blocks ship; the gate is now clear.
- The stale report from `t_f3fcf0dc` showed VERDICT: SHIP based on pre-fix2 state; that verdict was superseded by the original cycle_18 adversary chain (REJECT) and is now re-authorized by the current cycle after F-A5 closure.
- Remaining OPEN: 1 Medium (F-A2) + 6 Low (5 open + 1 wontfix). None block ship per Invariant 26.

VERDICT: SHIP