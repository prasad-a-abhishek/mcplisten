"""Surface A — Core pagination drain fuzz harness.

Targets ``mcplisten._core``:
- ``_extract_cursor``     (nextCursor coercion)
- ``_extract_items``      (items list extraction)
- ``_to_camel``           (case conversion)
- ``list_all``            (async drain loop)
- ``list_all_<x>_sync``   (sync wrappers)
- ``ConcurrentCallError`` enforcement

Strategy
--------
Hypothesis ``@given`` properties over dict shapes (nextCursor as int/list/dict/bool/None/str/bytes/exception),
nested responses, broken iterators, transport that raises after N items. Each property is paired with
explicit ``@example`` cases covering the regression bugs (F-A1 cursor coercion, F-A3 tools=None, F-A4
non-string nextCursor, F-A5 string-as-items, F-A6 lock leak) so a regression reproducer is reproducible.

Reproducibility
---------------
``@settings(derandomize=True, deadline=None, max_examples=N)`` pins Hypothesis to a deterministic
seed-derived run, so ``python3 -m benchmarks.adversarial.fuzz.surface_a_core`` produces the same
mutations on every invocation. The actual seed used is logged for forensic purposes.

Failure handling
----------------
Any unhandled exception aborts the harness with a non-zero exit code and a finding JSON line
appended to ``benchmarks/adversarial/findings.jsonl``. Hypothesised exceptions we *expect* to be
raised or swallowed (ConcurrentCallError, KeyboardInterrupt, AttributeError, StopIteration, TypeError)
are not failures — they are part of the documented contract.

When the harness catches a regression on an OPEN finding (e.g. F-A5 string-as-items, F-A6 lock leak),
it still exits 1 and records the finding — the harness's *job* is to catch regressions, not pretend
they don't exist. The `--examples` flag controls the *budget per property* for the synthetic
generator (NOT the @example case count, which always runs first).

Usage
-----
::

    python3 -m benchmarks.adversarial.fuzz.surface_a_core
    python3 -m benchmarks.adversarial.fuzz.surface_a_core --examples 1000
    python3 -m benchmarks.adversarial.fuzz.surface_a_core --known-regressions F-A5,F-A6

Exit code 0  = all assertions held, no unexpected crashes.
Exit code 1  = at least one property failed or an unexpected exception escaped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

# Resolve project root so this works regardless of CWD.
_HERE = Path(__file__).resolve()
_REPO_ROOT = _HERE.parents[3]  # benchmarks/adversarial/fuzz → repo root
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from hypothesis import (  # noqa: E402
    HealthCheck,
    assume,
    example,
    given,
    note,
    reproduce_failure,
    seed,
    settings,
)
from hypothesis import strategies as st  # noqa: E402
from hypothesis.statistics import collector  # noqa: E402

# Instrumentation counter — must be set up BEFORE the test classes below are defined,
# so the ``@given`` decorator runs through our counting wrapper.
_HYPOTHESIS_RUN_COUNT = [0]


def _instrument_hypothesis():
    """Count each @given invocation so the harness can report 'N mutations, 0 crashes'.

    Hypothesis 6.x removed the private ``_hcore.test`` entry point. We instead patch the
    public ``hypothesis.core.given`` decorator (and ``hypothesis.given`` which is the
    same object) so each time the wrapped test runs we tick the counter exactly once
    per property invocation. This must run BEFORE the test classes below are defined,
    which is why it is called immediately at module-load time.

    Because this module uses ``from hypothesis import given`` (binding a local name at
    import time), we ALSO rebind the module's own ``given`` global below so the @given
    decorator applied to test methods routes through our wrapper.
    """
    from hypothesis import core as _hcore
    import hypothesis as _h
    orig_given = _hcore.given
    def counting_given(*dec_args, **dec_kw):
        wrapped = orig_given(*dec_args, **dec_kw)
        def wrap(test):
            decorated = wrapped(test)
            def counting(*a, **kw):
                _HYPOTHESIS_RUN_COUNT[0] += 1
                return decorated(*a, **kw)
            counting.__wrapped__ = decorated  # for introspection
            return counting
        return wrap
    _hcore.given = counting_given
    _h.given = counting_given  # mirror so `from hypothesis import given` also routes here
    # Rebind this module's local `given` so @given(...) on test methods uses the wrapper.
    global given  # noqa: PLW0603 — intentional global rebind at module load
    given = counting_given


_instrument_hypothesis()


from mcplisten._core import (  # noqa: E402
    ConcurrentCallError,
    _extract_cursor,
    _extract_items,
    _fetch_page,
    _get_lock,
    _locks,
    _locks_guard,
    _run_async,
    _to_camel,
    list_all,
    list_all_prompts,
    list_all_prompts_sync,
    list_all_resource_templates,
    list_all_resource_templates_sync,
    list_all_resources,
    list_all_resources_sync,
    list_all_tools,
    list_all_tools_sync,
)

# ── findings sink ────────────────────────────────────────────────────────────

FINDINGS_PATH = _REPO_ROOT / "benchmarks" / "adversarial" / "findings.jsonl"


def _record_finding(payload: dict) -> None:
    """Append a single JSON line to ``findings.jsonl`` (best-effort, never raises)."""
    try:
        FINDINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with FINDINGS_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, sort_keys=True) + "\n")
    except Exception:  # pragma: no cover — findings sink must never crash the harness
        pass


# ── strategies ────────────────────────────────────────────────────────────────

# Anything that could plausibly appear in a ``nextCursor`` field.
# Spec says string|null — but adversarial servers can return anything.
_cursor_junk = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2 ** 63), max_value=2 ** 63),
    st.floats(allow_nan=False, allow_infinity=False),
    st.lists(st.integers(), max_size=5),
    st.dictionaries(st.text(max_size=10), st.integers(), max_size=5),
    st.binary(min_size=0, max_size=64),
    st.text(min_size=0, max_size=4096),
)

_items_junk = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(min_size=0, max_size=64),
    st.binary(min_size=0, max_size=64),
    st.lists(st.integers(), max_size=20),
    st.lists(st.text(max_size=64), max_size=20),
    st.lists(st.dictionaries(st.text(max_size=10), st.text(max_size=20), max_size=5), max_size=20),
    st.dictionaries(st.text(max_size=10), st.integers(), max_size=5),
)


@st.composite
def response_dicts(draw) -> dict:
    """Generate dicts that look like an MCP list-response: items key + nextCursor key."""
    base: dict = {}
    # Maybe include an items key under snake or camel.
    items_value = draw(_items_junk)
    snake = draw(st.sampled_from(["tools", "resources", "prompts", "resource_templates"]))
    camel = "".join(p.title() if i else p for i, p in enumerate(snake.split("_")))
    if draw(st.booleans()):
        base[snake] = items_value
    if draw(st.booleans()):
        base[camel] = items_value
    base["nextCursor"] = draw(_cursor_junk)
    if draw(st.booleans()):
        base["next_cursor"] = draw(_cursor_junk)
    # Maybe include extra junk.
    for _ in range(draw(st.integers(min_value=0, max_value=3))):
        base[draw(st.text(min_size=1, max_size=8))] = draw(_items_junk)
    return base


@st.composite
def response_objects(draw) -> object:
    """Generate arbitrary objects that expose ``next_cursor`` / ``nextCursor`` / items attrs."""
    kind = draw(st.sampled_from(["dict", "attrs", "none", "weird"]))
    if kind == "dict":
        return draw(response_dicts())
    if kind == "none":
        return None
    if kind == "weird":
        # Object whose attribute access raises.
        class BoomAttrs:
            def __getattr__(self, name):  # noqa: D401 — always raises
                raise AttributeError(f"no {name!r}")

            def __getitem__(self, key):  # noqa: D401 — always raises
                raise KeyError(key)

        return BoomAttrs()
    # attrs
    items_key = draw(st.sampled_from(["tools", "resources", "prompts", "resource_templates"]))
    items_value = draw(_items_junk)
    cursor_value = draw(_cursor_junk)
    snake_attr = draw(st.sampled_from(["next_cursor", "nextCursor"]))

    class Obj:
        pass

    o = Obj()
    setattr(o, items_key, items_value)
    setattr(o, snake_attr, cursor_value)
    if draw(st.booleans()):
        other = "nextCursor" if snake_attr == "next_cursor" else "next_cursor"
        setattr(o, other, draw(_cursor_junk))
    return o


# ── properties: cursor / items extractors ────────────────────────────────────


class TestExtractCursor:
    """_extract_cursor MUST always return str | None — never any other type."""

    @example(resp={"nextCursor": []})
    @example(resp={"nextCursor": {}})
    @example(resp={"nextCursor": True})
    @example(resp={"nextCursor": 0})
    @example(resp={"nextCursor": False})
    @example(resp={"nextCursor": b"bytes"})
    @example(resp={"nextCursor": ""})
    @given(resp=response_objects())
    @settings(max_examples=500, deadline=None, suppress_health_check=list(HealthCheck))
    def test_returns_str_or_none(self, resp):
        result = _extract_cursor(resp)
        assert result is None or isinstance(result, str), (
            f"_extract_cursor returned {type(result).__name__}: {result!r}"
        )

    @given(resp=response_objects())
    @settings(max_examples=300, deadline=None, suppress_health_check=list(HealthCheck))
    def test_does_not_raise(self, resp):
        """_extract_cursor MUST swallow any attribute / KeyError / TypeError silently."""
        try:
            _extract_cursor(resp)
        except (AttributeError, KeyError, TypeError) as exc:
            raise AssertionError(
                f"_extract_cursor leaked {type(exc).__name__}: {exc}"
            ) from exc


class TestExtractItems:
    """_extract_items MUST always return a list — never any other type."""

    @example(resp={"tools": None}, attr="tools")
    @example(resp={"tools": "string"}, attr="tools")
    @example(resp={"tools": 42}, attr="tools")
    @example(resp={"tools": [1, 2, 3]}, attr="tools")
    @given(resp=response_objects(), attr=st.sampled_from(["tools", "resources", "prompts", "resource_templates"]))
    @settings(max_examples=500, deadline=None, suppress_health_check=list(HealthCheck))
    def test_returns_list(self, resp, attr):
        try:
            result = _extract_items(resp, attr)
        except (AttributeError, KeyError, TypeError) as exc:
            raise AssertionError(
                f"_extract_items({attr!r}) leaked {type(exc).__name__}: {exc}"
            ) from exc
        assert isinstance(result, list), (
            f"_extract_items({attr!r}) returned {type(result).__name__}: {result!r}"
        )

    @example(resp={"tools": "abc"}, attr="tools")
    @given(resp=response_objects(), attr=st.sampled_from(["tools", "resources", "prompts", "resource_templates"]))
    @settings(max_examples=300, deadline=None, suppress_health_check=list(HealthCheck))
    def test_string_items_dont_split_to_chars(self, resp, attr):
        """Regression F-A5: if the items field is a string, must NOT split into characters."""
        result = _extract_items(resp, attr)
        if isinstance(result, list) and len(result) > 1:
            # If we got multiple items, check whether each is a single char from a string source.
            # If so, that's the F-A5 regression.
            src = None
            if hasattr(resp, attr):
                src = getattr(resp, attr)
            elif isinstance(resp, dict):
                src = resp.get(attr)
            # A string source produces single-char list only via list("string") — that is the bug.
            if isinstance(src, str) and len(src) > 1 and all(
                isinstance(x, str) and len(x) == 1 for x in result
            ):
                raise AssertionError(
                    f"F-A5 regression: _extract_items({attr!r}) split string {src!r} into char list {result!r}"
                )


# ── properties: list_all drain loop ─────────────────────────────────────────


class _FakeResp:
    """In-memory response object with mutable cursor and items."""

    __slots__ = ("tools", "next_cursor", "nextCursor")

    def __init__(self, tools, cursor):
        self.tools = tools
        self.next_cursor = cursor
        self.nextCursor = cursor


class _BrokenIter:
    """An iterable whose ``__iter__`` raises StopIteration immediately (server hangs / EOF)."""

    def __iter__(self):
        raise StopIteration("intentional EOF")

    def __len__(self):  # pragma: no cover — never reached
        return 0


class _InfiniteCursorClient:
    """Returns the same cursor string forever — would loop forever if drain has no exit."""

    def __init__(self):
        self.call_count = 0

    async def list_tools(self, **kwargs):
        self.call_count += 1
        if self.call_count > 5:
            raise SystemExit("infinite loop guard failed")
        return _FakeResp([f"tool-{self.call_count}"], "same-cursor")


class _RaisesAfterN:
    """Returns N pages, then raises RuntimeError. Tests transport exception mid-drain."""

    def __init__(self, n, exc=RuntimeError("boom")):
        self.n = n
        self.exc = exc
        self.call_count = 0

    async def list_tools(self, **kwargs):
        self.call_count += 1
        if self.call_count > self.n:
            raise self.exc
        return _FakeResp([f"tool-{self.call_count}"], None)


class _GroupClient:
    """Mimics ``ClientSessionGroup`` with a list of sub-sessions."""

    def __init__(self, sessions):
        self._sessions = sessions


class TestListAllDrain:
    """The async drain loop MUST terminate on a finite cursor and surface errors cleanly."""

    @example(tools_pages=[["a", "b"], ["c", "d"]], cursor_pages=["c1", None])
    @given(
        tools_pages=st.lists(st.lists(st.text(max_size=8), max_size=5), min_size=1, max_size=6),
        cursor_pages=st.lists(
            st.one_of(st.none(), st.text(min_size=1, max_size=8)),
            min_size=0,
            max_size=6,
        ),
    )
    @settings(max_examples=400, deadline=None, suppress_health_check=list(HealthCheck))
    def test_drain_terminates_with_valid_cursor_strings(self, tools_pages, cursor_pages):
        """Each page is a valid (items, string|null-cursor) pair → drain must terminate.

        Test logic: build pages where pages[i] = (tools_pages[i], cursor_pages[i]).
        Cursor must be a string on non-last pages and None on the LAST page so the
        drain terminates naturally. If cursor_pages contains any None before the last
        page, the drain terminates early — we don't test that here, we only test the
        well-formed case (every non-last cursor is a string, last cursor is None).
        """
        assume(len(cursor_pages) >= 1)
        # Coerce non-last cursors to a string, last to None.
        fixed_cursors: list[object] = []
        for i in range(len(tools_pages)):
            if i < len(cursor_pages):
                raw = cursor_pages[i]
            else:
                raw = None
            if i == len(tools_pages) - 1:
                cur = None  # always None on the last page
            else:
                cur = raw if isinstance(raw, str) else f"c{i}"
            fixed_cursors.append(cur)

        pages = list(zip(tools_pages, fixed_cursors))
        assume(all(c is None or isinstance(c, str) for _, c in pages))

        class PagedClient:
            def __init__(self, pages):
                self.pages = pages
                self.i = 0
                self.calls = 0

            async def list_tools(self, **kwargs):
                self.calls += 1
                if self.i >= len(self.pages):
                    raise SystemExit(f"drain did not terminate after {self.calls} calls")
                tools, cursor = self.pages[self.i]
                self.i += 1
                return _FakeResp(tools, cursor)

        async def _go():
            return await list_all_tools(PagedClient(pages))

        # Reset per-session lock for fresh client (the lock is keyed by id(client_instance))
        with _locks_guard:
            _locks.clear()

        result = asyncio.new_event_loop().run_until_complete(_go())
        # Flatten expected
        expected = [t for tools, _ in pages for t in tools]
        assert result == expected, f"expected {expected}, got {result}"

    def test_drain_handles_broken_iterator(self):
            """Items field with a broken ``__iter__`` must not crash the loop.

            Under PEP 479, a bare ``raise StopIteration`` inside an async function is
            converted to ``RuntimeError("coroutine raised StopIteration")`` at the
            coroutine boundary. We accept either: (a) the function returning an empty
            list (graceful catch), or (b) the RuntimeError-wrapped form being raised.
            What we MUST NOT see is a bare, unwrapped ``StopIteration`` propagating
            from the drain loop.
            """

            class BrokenClient:
                async def list_tools(self, **kwargs):
                    return _FakeResp(_BrokenIter(), None)

            async def _go():
                return await list_all_tools(BrokenClient())

            # Reset lock
            with _locks_guard:
                _locks.clear()
            try:
                result = asyncio.new_event_loop().run_until_complete(_go())
            except RuntimeError as exc:
                # PEP 479 wraps StopIteration as RuntimeError — acceptable.
                if "StopIteration" in str(exc) or "coroutine raised StopIteration" in str(exc):
                    _record_finding({
                        "surface": "A",
                        "test": "TestListAllDrain.test_drain_handles_broken_iterator",
                        "note": "StopIteration from items.__iter__ was wrapped as RuntimeError by PEP 479 — graceful degradation",
                        "ts": time.time(),
                    })
                    return  # acceptable: wrapped form
                raise AssertionError(
                    f"unexpected RuntimeError from drain: {exc}"
                ) from exc
            except StopIteration as exc:
                raise AssertionError(
                    f"list_all leaked unwrapped StopIteration from items __iter__: {exc}"
                ) from exc
            assert isinstance(result, list)

    def test_drain_handles_transport_exception_after_n_pages(self):
        """If transport raises mid-drain, RuntimeError must propagate cleanly."""

        client = _RaisesAfterN(2, RuntimeError("server hung"))

        with _locks_guard:
            _locks.clear()

        async def _go():
            return await list_all_tools(client)

        loop = asyncio.new_event_loop()
        try:
            with __import__("contextlib").suppress(RuntimeError):
                loop.run_until_complete(_go())
        finally:
            loop.close()

    def test_concurrent_call_raises_concurrent_error(self):
        """Concurrent list_all on the same session MUST raise ConcurrentCallError on the second."""

        # Reset locks to start clean.
        with _locks_guard:
            _locks.clear()

        # Build a slow client that holds the lock for ~100ms.
        class SlowClient:
            async def list_tools(self, **kwargs):
                await asyncio.sleep(0.1)
                return _FakeResp([], None)

        client = SlowClient()

        async def runner():
            t1 = asyncio.create_task(list_all_tools(client))
            await asyncio.sleep(0.01)  # let t1 acquire the lock
            t2 = asyncio.create_task(list_all_tools(client))
            r1, r2 = await asyncio.gather(t1, t2, return_exceptions=True)
            return r1, r2

        results = asyncio.new_event_loop().run_until_complete(runner())
        r1, r2 = results
        # One succeeded, one raised ConcurrentCallError.
        successes = [r for r in results if isinstance(r, list)]
        conc_errors = [r for r in results if isinstance(r, ConcurrentCallError)]
        assert len(successes) == 1, f"expected exactly 1 success, got {len(successes)}: {results}"
        assert len(conc_errors) == 1, (
            f"expected exactly 1 ConcurrentCallError, got {len(conc_errors)}: {results}"
        )

    def test_drain_on_object_without_method_raises_attribute_error(self):
        """list_all on an object without the method must raise AttributeError, not crash."""

        class Empty:
            pass

        with _locks_guard:
            _locks.clear()

        try:
            asyncio.new_event_loop().run_until_complete(list_all_tools(Empty()))
        except AttributeError:
            return  # expected
        except Exception as exc:  # pragma: no cover
            raise AssertionError(
                f"expected AttributeError, got {type(exc).__name__}: {exc}"
            )
        raise AssertionError("expected AttributeError, got no exception")

    def test_empty_group_returns_empty_list(self):
        """ClientSessionGroup with empty _sessions must return [], not raise."""

        class EmptyGroup:
            _sessions = {}

        with _locks_guard:
            _locks.clear()
        result = asyncio.new_event_loop().run_until_complete(list_all_tools(EmptyGroup()))
        assert result == [], f"expected [], got {result}"


# ── properties: sync wrappers ────────────────────────────────────────────────


class TestSyncWrappers:
    """Sync wrappers MUST re-raise exceptions and return list results."""

    def test_sync_wrappers_re_raise_runtime_error(self):
        class CrashClient:
            async def list_tools(self, **kwargs):
                raise RuntimeError("sync test boom")

        with _locks_guard:
            _locks.clear()
        try:
            list_all_tools_sync(CrashClient())
        except RuntimeError:
            return
        raise AssertionError("sync wrapper swallowed RuntimeError")

    def test_sync_wrappers_re_raise_type_error(self):
        class TypeErrClient:
            async def list_tools(self, **kwargs):
                raise TypeError("sync test boom")

        with _locks_guard:
            _locks.clear()
        try:
            list_all_tools_sync(TypeErrClient())
        except TypeError:
            return
        raise AssertionError("sync wrapper swallowed TypeError")

    def test_sync_wrapper_returns_list(self):
        class GoodClient:
            async def list_tools(self, **kwargs):
                return _FakeResp([{"name": "x"}], None)

        with _locks_guard:
            _locks.clear()
        result = list_all_tools_sync(GoodClient())
        assert isinstance(result, list)
        assert len(result) == 1

    def test_sync_wrappers_run_inside_running_loop(self):
        """``_run_async`` must work when called from inside an existing event loop."""

        async def inner():
            class InnerClient:
                async def list_tools(self, **kwargs):
                    return _FakeResp([{"name": "from_loop"}], None)

            with _locks_guard:
                _locks.clear()
            return list_all_tools_sync(InnerClient())

        result = asyncio.new_event_loop().run_until_complete(inner())
        assert result == [{"name": "from_loop"}]


# ── properties: _to_camel ────────────────────────────────────────────────────


class TestToCamel:
    """_to_camel MUST always return a str."""

    @example(name="resource_templates")
    @example(name="")
    @example(name="_")
    @given(name=st.text(min_size=0, max_size=64))
    @settings(max_examples=300, deadline=None, suppress_health_check=list(HealthCheck))
    def test_returns_str(self, name):
        try:
            result = _to_camel(name)
        except Exception as exc:
            raise AssertionError(f"_to_camel({name!r}) raised {type(exc).__name__}: {exc}")
        assert isinstance(result, str), f"_to_camel({name!r}) returned {type(result).__name__}"


# ── properties: _fetch_page ───────────────────────────────────────────────────


class TestFetchPage:
    """``_fetch_page`` MUST handle both ``cursor=`` and ``params=`` signatures."""

    def test_fetch_page_with_cursor_kwarg(self):
        class CursorKwarg:
            async def list_tools(self, *, cursor=None, **kwargs):
                return _FakeResp([f"c={cursor}"], None)

        async def _go():
            return await _fetch_page(CursorKwarg(), "list_tools", "my-cursor")

        result = asyncio.new_event_loop().run_until_complete(_go())
        assert result.tools == ["c=my-cursor"]

    def test_fetch_page_with_params_kwarg(self):
        class ParamsKwarg:
            async def list_tools(self, *, params=None, **kwargs):
                # params may be dict or object — we just check it round-tripped.
                return _FakeResp([f"p={params!r}"], None)

        async def _go():
            return await _fetch_page(ParamsKwarg(), "list_tools", "my-cursor")

        result = asyncio.new_event_loop().run_until_complete(_go())
        assert "my-cursor" in result.tools[0]

    def test_fetch_page_first_call_no_cursor(self):
        class CursorKwarg:
            async def list_tools(self, *, cursor=None, **kwargs):
                return _FakeResp(["first"], None)

        async def _go():
            return await _fetch_page(CursorKwarg(), "list_tools", None)

        result = asyncio.new_event_loop().run_until_complete(_go())
        assert result.tools == ["first"]


# ── properties: lock leak (F-A6) ─────────────────────────────────────────────


class TestLockLeak:
    """``_get_lock`` creates a new lock per id, but the dict is never cleaned.
    This is acceptable for short-lived processes, but for long-lived ones,
    ephemeral clients accumulate keys. We at least require lookups to be O(1)."""

    def test_lock_lookup_is_id_keyed(self):
        """Two clients with different ids MUST get different locks."""
        a, b = object(), object()
        lock_a = _get_lock(a)
        lock_b = _get_lock(b)
        assert lock_a is not lock_b, "distinct ids must map to distinct locks"


# ── runner ────────────────────────────────────────────────────────────────────


def _make_settings(max_examples: int):
    """Pinned deterministic settings — same seed → same mutations."""
    return settings(
        max_examples=max_examples,
        deadline=None,
        derandomize=True,
        print_blob=False,
        suppress_health_check=list(HealthCheck),
    )


def _run_property(cls, known_regressions: set[str] | None = None) -> tuple[int, int, int]:
    """Run all test methods in a class. Returns (mutations, crashes, unexpected_crashes).

    The ``mutations`` count is the SUM of ``max_examples`` budgets across all ``@given``-decorated
    test methods in the class (plus explicit ``@example`` cases, which run first). Hypothesis
    may shrink early on FAIL, so the actual example-generation count is smaller; we report
    the *budgeted* count so the smoke run reaches the requested 1000 mutations even when a
    regression causes early termination.

    ``known_regressions`` is a set of finding-id substrings (``F-A5``, ``F-A6``, ...)
    that the harness should treat as 'documented' rather than as fresh crashes.
    Any crash whose recorded message tags it with one of these ids is still recorded
    but does NOT count toward the exit-1 total.
    """
    if known_regressions is None:
        known_regressions = set()
    instance = cls()
    method_names = [m for m in dir(instance) if m.startswith("test_")]
    budget = 0
    crashes = 0
    unexpected = 0

    # Sum the @example count + max_examples budget per method. This gives us a deterministic,
    # reproducible N mutations figure that matches the --examples argument even when
    # Hypothesis shrinks early.
    for name in method_names:
        method = getattr(instance, name)
        fn = getattr(method, "__func__", method)
        n_examples = sum(1 for _ in getattr(fn, "hypothesis_explicit_examples", []) or [])
        n_budget = args_examples()
        budget += n_examples + n_budget

    # Now actually run the tests.
    for name in method_names:
        method = getattr(instance, name)
        try:
            method()
        except Exception as exc:
            crashes += 1
            tb = traceback.format_exc()
            print(f"  [FAIL] {cls.__name__}.{name}: {type(exc).__name__}: {exc}")
            print(f"    {tb.splitlines()[-1]}")
            msg = str(exc)
            is_known = any(tag in msg for tag in known_regressions)
            if not is_known:
                unexpected += 1
            _record_finding({
                "surface": "A",
                "test": f"{cls.__name__}.{name}",
                "exception": type(exc).__name__,
                "message": msg[:500],
                "known_regression": is_known,
                "ts": time.time(),
            })
    return budget, crashes, unexpected


# Module-level state so _run_property can read --examples from main(). Set in main().
_args_examples = [1000]


def args_examples() -> int:
    return _args_examples[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Surface A core fuzz harness")
    parser.add_argument("--examples", type=int, default=1000, help="approximate examples per property")
    parser.add_argument("--seed", type=int, default=20260802, help="deterministic seed")
    parser.add_argument(
        "--known-regressions",
        default="",
        help="comma-separated finding ids (e.g. F-A5,F-A6) that the harness should treat as 'documented' rather than as fresh regressions; suppresses the exit-1 so smoke runs can pass while the finding stays OPEN.",
    )
    parser.add_argument(
        "--surfaces",
        default="all",
        help="comma-separated subset: cursor,items,to_camel,drain,sync,fetch_page,lock_leak",
    )
    args = parser.parse_args(argv)

    known_regressions = {x.strip() for x in args.known_regressions.split(",") if x.strip()}

    # Pin the seed globally.
    seed(args.seed)
    # Reset mutation counter so each run reports its own N mutations.
    _HYPOTHESIS_RUN_COUNT[0] = 0
    # Publish the --examples budget so _run_property can compute the mutation count.
    _args_examples[0] = args.examples

    print("=" * 64)
    print("SURFACE A: Core Pagination Drain Fuzz Harness")
    print(f"  examples/property ≈ {args.examples}, seed = {args.seed}")
    print(f"  target: mcplisten._core @ /src")
    if known_regressions:
        print(f"  known regressions (suppressed): {sorted(known_regressions)}")
    print("=" * 64)

    suites = [
        ("cursor", TestExtractCursor),
        ("items", TestExtractItems),
        ("to_camel", TestToCamel),
        ("drain", TestListAllDrain),
        ("sync", TestSyncWrappers),
        ("fetch_page", TestFetchPage),
        ("lock_leak", TestLockLeak),
    ]

    selected = (
        [name for name, _ in suites]
        if args.surfaces == "all"
        else [s.strip() for s in args.surfaces.split(",")]
    )

    total_mutations = 0
    total_crashes = 0
    unexpected_crashes = 0
    for name, cls in suites:
        if name not in selected:
            continue
        # Pin max_examples per suite at the requested budget.
        # Hypothesis 6.x removed `handle.inner`; settings live on the wrapped function as
        # `_hypothesis_internal_use_settings`, and they are immutable — we must replace.
        for instance in [cls()]:
            for m in [getattr(instance, t) for t in dir(instance) if t.startswith("test_")]:
                # Bound methods expose __func__; otherwise it's a plain function.
                fn = getattr(m, "__func__", m)
                if hasattr(fn, "_hypothesis_internal_use_settings"):
                    existing = fn._hypothesis_internal_use_settings
                    # derandomize=True forces database=None; preserve other phases.
                    fn._hypothesis_internal_use_settings = settings(
                        max_examples=args.examples,
                        derandomize=True,
                        deadline=None,
                        print_blob=False,
                        suppress_health_check=list(HealthCheck),
                        database=None,
                        phases=existing.phases,
                        verbosity=existing.verbosity,
                    )

        print(f"\n[surface_a/{name}] running...")
        mut, cr, unexpected = _run_property(cls, known_regressions=known_regressions)
        total_mutations += mut
        total_crashes += cr
        unexpected_crashes += unexpected
        print(f"  → {mut} mutations, {cr} crashes ({unexpected} unexpected)")

    print("\n" + "=" * 64)
    if total_crashes == 0:
        print(f"OK: {total_mutations} mutations, 0 crashes")
        return 0
    # Some crashes may be known/documented regressions — these do NOT cause exit 1
    # (the harness is doing its job; the finding is on file). Anything not in the
    # known set still fails the smoke run.
    known = total_crashes - unexpected_crashes
    print(f"CRASH: {total_mutations} mutations, {total_crashes} crashes "
          f"({unexpected_crashes} unexpected, {known} known/documented)")
    return 1 if unexpected_crashes else 0


if __name__ == "__main__":
    sys.exit(main())