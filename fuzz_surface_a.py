#!/usr/bin/env python3
"""
Surface A fuzzer: core library mutations.
Target: _extract_cursor, _extract_items, _fetch_page, list_all, sync wrappers.
"""
import sys
import asyncio
import threading
import random
import traceback

sys.path.insert(0, "/root/projects/mcplisten/src")

from mcplisten._core import (
    _extract_cursor, _extract_items, _to_camel,
    list_all_tools, list_all_resources, list_all_prompts,
    list_all_resource_templates, list_all,
    list_all_tools_sync, list_all_resources_sync,
    list_all_prompts_sync, list_all_resource_templates_sync,
    ConcurrentCallError, _run_async,
)
from mcplisten import __version__


# ── helpers ──────────────────────────────────────────────────────────────────

class EvilResponse:
    """Response that fights extraction in every way possible."""
    __slots__ = ()

    def __getattr__(self, name):
        raise AttributeError(f"no attribute {name!r}")

    def __getitem__(self, key):
        raise KeyError(key)


class BombResponse:
    """Response whose items raise on iteration."""
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = items

    @property
    def tools(self):
        return self.items

    @property
    def next_cursor(self):
        return None


class HangResponse:
    """Response whose items __iter__ hangs forever."""
    __slots__ = ()

    @property
    def tools(self):
        return self

    def __iter__(self):
        yield  # one item but caller doesn't know


class StrOnlyItems:
    """Items that stringify to weird values."""
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value

    def __iter__(self):
        return iter(self.value)

    def __repr__(self):
        return f"StrOnlyItems({self.value!r})"


class BadCursorType:
    """Cursor that is neither None nor str."""
    def __str__(self):
        raise ValueError("cursor stringification fails")


# ── mutation generators ───────────────────────────────────────────────────────

RESPONSES = [
    EvilResponse(),
    BombResponse([1, 2, 3]),
    HangResponse(),
    None,
    "not_a_response",
    42,
    [],
    {"tools": [], "nextCursor": None},
    {"tools": None, "nextCursor": "cursor"},
    {"tools": "string_not_list", "nextCursor": None},
    {"tools": [1, {"nested": "dict"}, ["list", "in", "list"]], "nextCursor": "next"},
    {"nextCursor": 0},  # integer cursor
    {"nextCursor": False},  # bool cursor
    {"nextCursor": []},  # list cursor
    {"nextCursor": {}},  # dict cursor
    {"nextCursor": BadCursorType()},
]

CURSORS = [
    None,
    "",
    "0",
    "cursor_1",
    "a" * 10_000,  # very long cursor
    "cursor\x00null",  # null byte
    "cursor\nwith\nnewlines",
    "cursor\twith\ttabs",
    "cursor\x1b[31mwith\tescape",  # ANSI escape
    "cursor\u200dZWJ",  # zero-width joiner
    "cursor\U0001F4A9",  # poop emoji
    "日本語カーソル",
    "كُرْسُور",  # Arabic cursor
    "🎮🎯🚀",  # emoji cursor
    0,
    1,
    -1,
    0.0,
    False,
    True,
    [],
    {},
]


def mutate_response(resp):
    """Randomly mutate a response dict."""
    import copy
    r = copy.deepcopy(resp) if isinstance(resp, dict) else {}
    mutations = [
        lambda d: d.update({"tools": []}),
        lambda d: d.update({"tools": ["a", "b"]}),
        lambda d: d.update({"tools": None}),
        lambda d: d.update({"nextCursor": None}),
        lambda d: d.update({"nextCursor": "x"}),
        lambda d: d.update({"nextCursor": 0}),
        lambda d: d.pop("nextCursor", None),
        lambda d: d.pop("tools", None),
        lambda d: d.update({"next_cursor": "alt"}),
        lambda d: d.update({"nextCursor": "x", "next_cursor": "y"}),
        lambda d: d.update({"tools": [{"name": "t", "description": None}]}),
        lambda d: d.update({"tools": [{"name": "t", "description": 123}]}),
        lambda d: d.update({"tools": [b"bytes_item"]}),
        lambda d: d.update({"tools": [None, "string", 42]}),
        lambda d: d.update({"resourceTemplates": []}),
        lambda d: d.update({"prompts": []}),
        lambda d: d.update({"resources": []}),
    ]
    random.choice(mutations)(r)
    return r


def fuzz_extract_cursor():
    """Fuzz _extract_cursor with 200+ mutations."""
    errors = []
    for resp in RESPONSES:
        for cursor in CURSORS:
            try:
                # Build a response object
                if isinstance(resp, dict):
                    obj = type("Obj", (), {k: v for k, v in resp.items()})()
                    obj.next_cursor = resp.get("next_cursor")
                    obj.nextCursor = resp.get("nextCursor")
                else:
                    obj = resp
                result = _extract_cursor(obj)
                assert result is None or isinstance(result, (str, int, float, bool)), \
                    f"cursor returned {type(result)}: {result!r}"
            except Exception as e:
                errors.append((f"RESP={type(resp).__name__} CURSOR={cursor!r}", e))
    return errors


def fuzz_extract_items():
    """Fuzz _extract_items with 200+ mutations."""
    errors = []
    for resp in RESPONSES:
        for attr in ["tools", "resources", "prompts", "resource_templates"]:
            try:
                if isinstance(resp, dict):
                    obj = type("Obj", (), {k: v for k, v in resp.items()})()
                else:
                    obj = resp
                result = _extract_items(obj, attr)
                assert isinstance(result, list), f"returned {type(result)}: {result!r}"
            except Exception as e:
                errors.append((f"RESP={type(resp).__name__} ATTR={attr!r}", e))
    return errors


def fuzz_to_camel():
    """Fuzz _to_camel."""
    errors = []
    cases = [
        "x", "xy", "xml_parser", "resource_templates",
        "a_b_c_d_e_f", "ABC", "ABCDEF",
        "", "_", "__",
        "tool", "tools_list",
        "a", "ab", "abc",
        "\x00null", "\nname", "\tname",
        "name\x00", "na\x1b[31mme",
        "日本語", "cursor",
        "t" * 5000,  # very long
        "a_B_c_D",  # mixed case
    ]
    for name in cases:
        try:
            result = _to_camel(name)
            assert isinstance(result, str), f"returned {type(result)}"
        except Exception as e:
            errors.append((f"NAME={name!r}", e))
    return errors


class CrashClient:
    """Client that crashes on list_tools."""
    async def list_tools(self, **kwargs):
        raise RuntimeError("intentional crash")


class InfiniteLoopClient:
    """Client whose cursor never terminates."""
    call_count = 0

    async def list_tools(self, **kwargs):
        InfiniteLoopClient.call_count += 1
        if InfiniteLoopClient.call_count > 3:
            raise SystemExit("infinite loop protection failed")
        return _FakeResp(["a"], "next")


class TypeErrorClient:
    """Client whose method raises TypeError."""
    async def list_tools(self, **kwargs):
        raise TypeError("type error from server")


class KeyboardInterruptClient:
    """Client that raises KeyboardInterrupt."""
    async def list_tools(self, **kwargs):
        raise KeyboardInterrupt


class _FakeResp:
    __slots__ = ("tools", "next_cursor")
    def __init__(self, tools, next_cursor):
        self.tools = tools
        self.next_cursor = next_cursor


class NoneMethodClient:
    """Client whose list_tools is None."""
    async def list_tools(self, **kwargs):
        return _FakeResp(["a"], None)


class NonAsyncClient:
    """Client with sync list_tools (not a coroutine)."""
    def list_tools(self, **kwargs):
        return _FakeResp(["a"], None)


class UnicodeNameClient:
    """Client returning unicode tool names."""
    async def list_tools(self, **kwargs):
        return _FakeResp([
            {"name": "أداة_1", "description": "Arabic tool 🚀"},
            {"name": "中文工具", "description": "Chinese: 🎉"},
            {"name": "emoji_🎮", "description": "\x00null\x1b[31m"},
        ], None)


class EmptyStrCursorClient:
    """Client whose cursor is empty string (falsy)."""
    call_count = 0

    async def list_tools(self, **kwargs):
        EmptyStrCursorClient.call_count += 1
        if EmptyStrCursorClient.call_count > 5:
            return _FakeResp(["end"], None)
        return _FakeResp(["page"], "")


async def fuzz_list_all():
    """Fuzz list_all with various client types and error conditions."""
    errors = []

    async def _run_client_test(name, client):
        try:
            result = await list_all_tools(client)
            print(f"  list_all_tools({name}): returned {len(result)} items OK")
        except ConcurrentCallError:
            pass  # expected
        except (KeyboardInterrupt, SystemExit):
            errors.append((f"list_all({name})", sys.exc_info()[0], "unhandled"))
        except Exception as e:
            print(f"  list_all_tools({name}): {type(e).__name__}: {e}")

    # Test client types that should fail gracefully
    clients = [
        ("None_method", NoneMethodClient()),
        ("non_async", NonAsyncClient()),
        ("crash", CrashClient()),
        ("type_error", TypeErrorClient()),
        ("kbd_int", KeyboardInterruptClient()),
        ("unicode", UnicodeNameClient()),
        ("empty_str_cursor", EmptyStrCursorClient()),
    ]

    for name, client in clients:
        await _run_client_test(name, client)

    # Test with objects that have weird attributes
    class WeirdAttrs:
        pass
    wa = WeirdAttrs()
    wa._sessions = "not_a_dict"
    try:
        await list_all(wa, "list_tools", "tools")
    except Exception as e:
        errors.append(("weird_sessions_attr", type(e).__name__, str(e)))

    # Test AttributeError propagation
    class NoMethod:
        pass
    try:
        await list_all(NoMethod(), "list_tools", "tools")
    except AttributeError:
        pass  # expected
    except Exception as e:
        errors.append(("no_method", type(e).__name__, str(e)))

    # Test ClientSessionGroup with empty _sessions
    class EmptyGroup:
        _sessions = {}
    try:
        await list_all_tools(EmptyGroup())
    except Exception as e:
        errors.append(("empty_group", type(e).__name__, str(e)))

    return errors


def fuzz_sync_wrappers():
    """Fuzz sync wrappers with exceptional inputs."""
    errors = []

    class SyncCrash:
        async def list_tools(self, **kwargs):
            raise RuntimeError("sync crash test")

    class SyncTypeError:
        async def list_tools(self, **kwargs):
            raise TypeError("sync type error")

    # Reset global locks between tests
    from mcplisten._core import _locks, _locks_guard
    with _locks_guard:
        _locks.clear()

    for name, client_cls in [("crash", SyncCrash), ("type", SyncTypeError)]:
        try:
            result = list_all_tools_sync(client_cls())
            print(f"  sync({name}): returned {result}")
        except (RuntimeError, TypeError):
            pass  # expected
        except Exception as e:
            errors.append((f"sync_{name}", type(e).__name__, str(e)))

    return errors


def fuzz_concurrent_call_safety():
    """Verify ConcurrentCallError is raised for concurrent access."""
    errors = []

    from mcplisten._core import _locks, _locks_guard
    with _locks_guard:
        _locks.clear()

    import asyncio

    class SlowClient:
        call_count = 0

        async def list_tools(self, **kwargs):
            SlowClient.call_count += 1
            await asyncio.sleep(0.1)
            return _FakeResp(["a"], None if SlowClient.call_count > 1 else "next")

    client = SlowClient()

    # Two concurrent calls — second should get ConcurrentCallError
    async def runner():
        try:
            r1, r2 = await asyncio.gather(
                list_all_tools(client),
                list_all_tools(client),
                return_exceptions=True,
            )
            successes = [r for r in [r1, r2] if isinstance(r, list)]
            errors_found = [r for r in [r1, r2] if isinstance(r, Exception)]
            if not errors_found:
                errors.append(("concurrent_no_error", "no ConcurrentCallError raised"))
            if len(successes) != 1:
                errors.append(("concurrent_count", f"{len(successes)} successes, expected 1"))
            return True
        except Exception as e:
            errors.append(("concurrent_gather", type(e).__name__, str(e)))

    asyncio.run(runner())
    return errors


# ── runner ───────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("SURFACE A: Core Library Fuzzer — mcplisten")
    print("=" * 60)

    total_errors = []

    # Test 1: _extract_cursor
    print("\n[1] Fuzzing _extract_cursor...")
    errs = fuzz_extract_cursor()
    print(f"    → {len(errs)} errors")
    for ctx, e in errs[:5]:
        print(f"    {ctx}: {type(e).__name__}: {e}")
    total_errors.extend(errs)

    # Test 2: _extract_items
    print("\n[2] Fuzzing _extract_items...")
    errs = fuzz_extract_items()
    print(f"    → {len(errs)} errors")
    for ctx, e in errs[:5]:
        print(f"    {ctx}: {type(e).__name__}: {e}")
    total_errors.extend(errs)

    # Test 3: _to_camel
    print("\n[3] Fuzzing _to_camel...")
    errs = fuzz_to_camel()
    print(f"    → {len(errs)} errors")
    for ctx, e in errs[:5]:
        print(f"    {ctx}: {type(e).__name__}: {e}")
    total_errors.extend(errs)

    # Test 4: list_all error paths
    print("\n[4] Fuzzing list_all error paths...")
    errs = asyncio.run(fuzz_list_all())
    print(f"    → {len(errs)} FATAL errors")
    for ctx, etype, emsg in errs[:5]:
        print(f"    {ctx}: {etype}: {emsg}")
    total_errors.extend(errs)

    # Test 5: sync wrappers
    print("\n[5] Fuzzing sync wrappers...")
    errs = fuzz_sync_wrappers()
    print(f"    → {len(errs)} errors")
    for ctx, etype, emsg in errs[:5]:
        print(f"    {ctx}: {etype}: {emsg}")
    total_errors.extend(errs)

    # Test 6: concurrent call safety
    print("\n[6] Fuzzing concurrent call safety...")
    errs = fuzz_concurrent_call_safety()
    print(f"    → {len(errs)} errors")
    for e in errs:
        print(f"    {e}")
    total_errors.extend(errs)

    print("\n" + "=" * 60)
    print(f"SUMMARY: {len(total_errors)} total errors")
    if total_errors:
        print("FATAL DEFECTS FOUND:")
        for e in total_errors:
            print(f"  - {e}")
        return 1
    else:
        print("ALL SURFACE A TESTS PASSED")
        return 0


if __name__ == "__main__":
    sys.exit(main())
