# TRIAGE.md — cycle_18 mcplisten adversarial findings triage

**Task:** t_ad1f2a5c (cycle_18/adversary/04) | **Commit:** 7e4c2fc (HEAD) | **Role:** @repo-adversary
**Date:** 2026-08-02
**Inputs:** card 03 fuzz execution (30058 mutations, 3 known-regression crashes), card 01 manual audit (VULN_AUDIT.md), stale report from t_f3fcf0dc

---

## 1. Summary

| Metric | Count |
|--------|-------|
| **Total findings** | 10 |
| **Closed** (verified by fix2 then re-fuzz on HEAD) | 3 |
| **Open** | 7 |
| **— of which Wontfix** | 1 (F-C1, status=open, disposition=wontfix) |
| **Critical** | 0 |
| **High** | 1 (F-A5 — data corruption) |
| **Medium** | 1 (F-A2 — KeyboardInterrupt) |
| **Low** | 4 open + 1 wontfix |

**Verdict:** **DIRTY.** One HIGH (F-A5 data corruption) and one MEDIUM (F-A2 graceful-shutdown) are OPEN and reachable by unauthenticated MCP-server input. Both must be remediated before FUZZING_REPORT.md can mark complete. Per the @repo-adversary role's verified-outcome gate (HIGHEST_QUALITY_REPO.md invariant 26), this cycle is **blocked** from ship until F-A5 is fixed.

---

## 2. Ranked findings table (severity desc, then exploitability desc)

Ranked by severity desc; within tier, by exploitability (unauthenticated > local-only). Wontfix listed last.

| # | ID | Severity | File:line | Surface | Exploitability | Status | Minimized input (proof) |
|---|----|----------|-----------|---------|----------------|--------|--------------------------|
| 1 | F-A5 | **High** | `_core.py:129` | A | **Unauthenticated** (any MCP server) | OPEN | `{'tools': '00'}` → `_extract_items` returns `['0','0']` (data corruption) |
| 2 | F-A2 | Medium | `_core.py:279` | A | Local-only (SIGINT) | OPEN | `client.list_tools` raises `KeyboardInterrupt` → propagates unhandled in `list_all` |
| 3 | F-B-CLI-INTTOOLS | Low | `cli.py:194` | B | **Unauthenticated** (any MCP server) | OPEN | `{'tools': 42}` → `_ToolsResponse.__init__` raises `TypeError('int' object is not iterable)` |
| 4 | F-B-HANG | Low | `cli.py:335` | B | Local-only (user input) | OPEN | `list-tools -- echo` → CLI hangs indefinitely (subprocess stays open on stdin) |
| 5 | F-A6 | Low | `_core.py:63` | A | Local-only (no untrusted input) | OPEN | 1000 distinct client objects → `_locks` retains 1000 entries after `clients.clear()` |
| 6 | F-B1 | Low | `cli.py:285` | B | Local-only (CLI inherits parent env) | OPEN | `env = dict(os.environ)` at line 285 — subprocess inherits all parent env vars |
| 7 | F-A1 | ~~Medium~~ | `_core.py:100` | A | n/a | **CLOSED** | `{'nextCursor': []}` → `_extract_cursor` returns `None` ✅ |
| 8 | F-A3 | ~~Low~~ | `cli.py:194` | B | n/a | **CLOSED** | `{'tools': None}` → `_ToolsResponse().tools == []` ✅ |
| 9 | F-A4 | ~~Low~~ | `cli.py:196` | B | n/a | **CLOSED** | `{'nextCursor': 42}` → `_ToolsResponse().next_cursor is None` ✅ |
| 10 | F-C1 | Low | `cli.py:175` | C | N/A (design choice) | **WONTFIX** (status=open, disposition=wontfix) | Malformed JSON lines silently skipped; intentional per VULN_AUDIT §F-C1 |

---

## 3. Per-finding narrative

### F-A5 — HIGH — OPEN — data corruption (unauthenticated)
**File:** `src/mcplisten/_core.py:129` (`_extract_items`)

**Repro (deterministic, current HEAD):**
```python
from mcplisten._core import _extract_items
_extract_items({"tools": "00"}, "tools")  # → ['0', '0']   ⚠️ should be ['00'] or []
```

**Why HIGH:** A misbehaving — or hostile — MCP server can return `tools` as a string instead of a list, and `_extract_items` silently splits it into a char list. The caller then iterates the char list, treating each character as a "tool". This is data corruption: identical code path is used for `tools`, `resources`, `prompts`, `resource_templates`. Effect is observable only when the server deviates from the MCP spec, but the spec invariant is not enforced.

**Why unauthenticated:** Any MCP server invocation path reaches this. No authentication boundary protects the input.

**Re-discovery:** Fuzz harness `TestExtractItems.test_string_items_dont_split_to_chars` (surface_a_core.py) fails on HEAD with `F-A5 regression: _extract_items('tools') split string '00' into char list ['0', '0']`. Documented in EXECUTION_LOG §4 as the single most-rediscovered finding (3+ occurrences across 30058 mutations).

**Fix sketch (one-line, analogous to F-A1 guard):**
```python
return list(items) if isinstance(items, list) else ([] if isinstance(items, (str, bytes, int, float, bool, type(None))) else [items])
```
or more cleanly: `if isinstance(items, (list, tuple)): return list(items); return []` (rejects strings AND scalar wrappers).

**Status:** OPEN — fix2 (commit 8612f3d) addressed F-A1 type guard but the analogous guard for `_extract_items` is missing.

---

### F-A2 — MEDIUM — OPEN — degraded UX (local-only)
**File:** `src/mcplisten/_core.py:279` (drain loop in `list_all`)

**Repro (deterministic, current HEAD):**
```python
import asyncio
from mcplisten._core import list_all_tools

class KIClient:
    async def list_tools(self, **kwargs):
        raise KeyboardInterrupt

asyncio.run(list_all_tools(KIClient()))
# → KeyboardInterrupt propagates unhandled (no traceback suppression, no friendly message)
```

**Why MEDIUM:** Local-only (attacker would need to send SIGINT, which is the same user). The CLI's `main()` catches `Exception`, which does NOT catch `KeyboardInterrupt` (it's a `BaseException` subclass). The result is an unhandled traceback instead of a clean "interrupted, partial results returned" message. Degraded UX, not security.

**Why OPEN:** Out of fix2 scope (re-QA2 t_b8d6ed93 confirmed fix2 covered only malformed input handling, not BaseException handling).

**Fix sketch:** Wrap the drain loop in `try/except (KeyboardInterrupt, asyncio.CancelledError)` and re-raise with a clean message after cleanup.

---

### F-B-CLI-INTTOOLS — LOW — OPEN — TypeError on unauthenticated input
**File:** `src/mcplisten/cli.py:194` (`_ToolsResponse.__init__`)

**Repro (deterministic, current HEAD):**
```python
from mcplisten.cli import _ToolsResponse
_ToolsResponse({"tools": 42})
# → TypeError: 'int' object is not iterable
```

**Why LOW (not MEDIUM):** The TypeError is caught by the CLI's outer `try/except Exception` in `main()` and turned into a traceback + exit code 1. No data corruption, no code path past the input parsing. The server's misbehavior is reflected in the exit code, which is the correct behavior.

**Why unauthenticated:** Same as F-A5 — any MCP server returning tools as a non-list, non-`None` value triggers the crash.

**Why OPEN:** fix2's `list(result.get('tools') or [])` only handles falsy values (`None`, `0`, `''`, `[]`). Truthy non-list values (int 42, str 'abc', dict) still raise TypeError or split strings. The guard pattern is incomplete — needs an `isinstance(items, (list, tuple))` check, not a truthiness check.

**Re-discovery:** Fuzz harness `TestResponseClasses.test_response_classes_never_crash` (surface_b_cli.py) reproduces with `{'tools': 42}` on every run with `known_regression=True`.

**Fix sketch:** Replace `list(result.get('tools') or [])` with `list(result.get('tools')) if isinstance(result.get('tools'), list) else []`.

---

### F-B-HANG — LOW — OPEN — subprocess hang on echo
**File:** `src/mcplisten/cli.py:335` (`main()`)

**Repro (deterministic, current HEAD):**
```bash
$ timeout 5 python3 -m mcplisten list-tools -- echo
# does NOT exit; timeout 5 kills it
$ echo $?
124   # = timeout
```

**Why LOW:** Local-only — the user is the one who passed `echo` as the subprocess. The CLI correctly forwards the subprocess to the MCP client, but does not enforce a timeout on the JSON-RPC framing. Many simple commands (e.g. `cat`, `echo`) keep stdin open indefinitely.

**Why OPEN:** No fix attempted. The fix is to add a per-message timeout on the read loop OR a global subprocess timeout.

**Re-discovery:** Fuzz harness `TestMainArgv.test_main_never_unhandled_crashes` (surface_b_cli.py) reproduces with `['list-tools', '--', 'echo']` on every run with `known_regression=True`.

**Fix sketch:** Add a `--timeout` flag (default 30s) and start a watcher that kills the subprocess after N seconds.

---

### F-A6 — LOW — OPEN — `_locks` memory leak
**File:** `src/mcplisten/_core.py:63` (`_locks` dict + `_get_lock`)

**Repro (deterministic, current HEAD):**
```python
from mcplisten import _core
_core._locks.clear()
clients = []
for i in range(1000):
    c = object()
    clients.append(c)
    _core._get_lock(c)  # adds entry to _locks
clients.clear()         # drop ref to client objects
# _locks STILL has 1000 Lock entries — no weakref, no eviction
```

**Why LOW:** Local-only (no untrusted input). Affects long-running processes with many ephemeral clients (e.g. a server that creates per-request MCP clients). Memory growth is bounded by client count over the program's lifetime.

**Why OPEN:** No fix attempted. WeakValueDictionary or weakref-based key would fix it.

**Fix sketch:** Use `weakref.WeakValueDictionary` or change `_get_lock` to use `weakref.WeakKeyDictionary` keyed by the client object (which doesn't work for plain objects) or a `weakref.finalize` hook to evict on garbage collection.

---

### F-B1 — LOW — OPEN — full parent env inherited
**File:** `src/mcplisten/cli.py:285`

**Repro:** Read cli.py:285 — `env = dict(os.environ)` — subprocess inherits all parent env vars.

**Why LOW:** Local-only. The CLI is invoked interactively by the same user, so any secrets in the parent env are already visible to the user. The leak is to the SUBPROCESS, not to the network.

**Why OPEN:** Design choice — needed for PYTHONPATH / venv activation. Documented in VULN_AUDIT.

**Fix sketch (if desired):** Construct a minimal env (only `PATH`, `LANG`, `LC_ALL`, `HOME`, `TMPDIR`) and pass to subprocess.

---

### F-A1 — CLOSED ✅
**Was:** Reported as OPEN in stale report from t_f3fcf0dc.
**Closed by:** fix2 t_2b0fd9db (commit 8612f3d).
**Verified:** `_extract_cursor({"nextCursor": []})` → `None` on current HEAD (`src/mcplisten/_core.py:100`).
**Stale report claim:** ❌ "F-A1 OPEN" — inaccurate.

---

### F-A3 — CLOSED ✅
**Was:** Reported as OPEN in stale report.
**Closed by:** fix2 t_2b0fd9db (commit 8612f3d).
**Verified:** `_ToolsResponse({"tools": None}).tools == []` on current HEAD (`src/mcplisten/cli.py:194`).
**Stale report claim:** ❌ "F-A3 OPEN" — inaccurate.

---

### F-A4 — CLOSED ✅
**Was:** Reported as OPEN in stale report.
**Closed by:** fix2 t_2b0fd9db (commit 8612f3d).
**Verified:** `_ToolsResponse({"nextCursor": 42}).next_cursor is None` on current HEAD (`src/mcplisten/cli.py:196`).
**Stale report claim:** ❌ "F-A4 OPEN" — inaccurate.

---

### F-C1 — WONTFIX
**File:** `src/mcplisten/cli.py:175` (`_read_loop` JSON decode)
**Status:** Design choice — silent skip of malformed JSON lines is intentional (robust framing). Documented in VULN_AUDIT.md §F-C1. No remediation planned.

---

## 4. Prior findings verification (mandated by card spec)

| Prior ID | Severity | Stale report | This card's verdict | Evidence |
|---------|----------|--------------|---------------------|----------|
| **F-A1** | MED | OPEN (stale) | **CLOSED** | fix2 added `isinstance(cur, str)` guard; verified `{'nextCursor': []}` → None |
| **F-A2** | MED | OPEN | **OPEN** | Not in fix2 scope; SIGINT propagates unhandled in `list_all` drain loop |
| **F-A3** | LOW | OPEN (stale) | **CLOSED** | fix2 added `or []` guard; verified `{'tools': None}` → `[]` |
| **F-A4** | LOW | OPEN (stale) | **CLOSED** | fix2 added `isinstance(c, str)` guard; verified `{'nextCursor': 42}` → None |

**Bottom line:** 3 of 4 prior findings were CLOSED by fix2; the stale report was outdated. F-A2 was the only one still OPEN (and out of fix2's scope).

---

## 5. Evidence index

| Finding | Evidence file | Repro command |
|---------|---------------|---------------|
| F-A1 | `src/mcplisten/_core.py:100` | `python3 -c "from mcplisten._core import _extract_cursor; print(_extract_cursor({'nextCursor': []}))"` |
| F-A2 | `src/mcplisten/_core.py:279` | `python3 -c "import asyncio; from mcplisten._core import list_all_tools; asyncio.run(list_all_tools(type('K', (), {'list_tools': lambda s, **k: (_ for _ in ()).throw(KeyboardInterrupt)})()))"` |
| F-A3 | `src/mcplisten/cli.py:194` | `python3 -c "from mcplisten.cli import _ToolsResponse; print(_ToolsResponse({'tools': None}).tools)"` |
| F-A4 | `src/mcplisten/cli.py:196` | `python3 -c "from mcplisten.cli import _ToolsResponse; print(_ToolsResponse({'nextCursor': 42}).next_cursor)"` |
| F-A5 | `src/mcplisten/_core.py:129` | `python3 -c "from mcplisten._core import _extract_items; print(_extract_items({'tools': '00'}, 'tools'))"` |
| F-A6 | `src/mcplisten/_core.py:63` | see §3 narrative |
| F-B1 | `src/mcplisten/cli.py:285` | `grep -n 'os.environ' src/mcplisten/cli.py` |
| F-B-HANG | `src/mcplisten/cli.py:335` | `timeout 5 python3 -m mcplisten list-tools -- echo` (exit 124) |
| F-B-CLI-INTTOOLS | `src/mcplisten/cli.py:194` | `python3 -c "from mcplisten.cli import _ToolsResponse; print(_ToolsResponse({'tools': 42}))"` |
| F-C1 | `src/mcplisten/cli.py:175` | `grep -n 'JSONDecodeError' src/mcplisten/cli.py` |

---

## 6. Card completion

- **Deliverables (this card):**
  - `benchmarks/adversarial/findings.jsonl` — 10 findings (3 closed, 6 open, 1 wontfix), clean schema
  - `benchmarks/adversarial/TRIAGE.md` — this file

- **Hard constraints honoured:**
  - ✅ 0 follow-up cards minted (triage only; fix-card is a separate decision for the orchestrator)
  - ✅ 0 findings skipped from card 03 (F-A5, F-B-HANG, F-B-CLI-INTTOOLS all triaged)
  - ✅ 0 findings closed without re-fuzz verification on current HEAD
  - ✅ All 4 prior findings (F-A1, F-A2, F-A3, F-A4) re-verified by direct repro
  - ✅ Findings table schema matches task spec

- **Next card (recommended, NOT minted):**
  - **Fix card** for F-A5 (HIGH, data corruption) — must precede FUZZING_REPORT.md completion
  - Optional fix card for F-A2 (MEDIUM, degraded UX) — could be deferred
  - Optional fix card for F-B-CLI-INTTOOLS (LOW) — could be deferred
  - F-B-HANG, F-A6, F-B1 — LOW, no immediate action required
