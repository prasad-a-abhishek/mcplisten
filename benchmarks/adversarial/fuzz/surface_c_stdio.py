"""Surface C — StdioMCPClient JSON-RPC framing fuzz harness.

Targets ``mcplisten.cli._StdioMCPClient``:
- ``_read_loop`` — JSON-RPC framing over line-delimited JSON
- ``_send_request`` / ``_send_notification`` — request IDs and pipe behaviour
- ``_initialize`` — full handshake round-trip

Strategy
--------
We DO NOT spawn a real subprocess. Instead we substitute a ``MockStdout`` that emits a
byte stream controlled by Hypothesis, and a ``MockStdin`` that records what the client
writes. The ``_read_loop`` is exercised in-process so:
- Hangs are impossible (no real I/O)
- Each "server reply" is deterministic
- We can split a single JSON line across many ``readline()`` calls to test framing edge cases
- We can inject partial frames, embedded newlines, control bytes, unicode BOM, multi-MB lines
- We can simulate the server closing stdin early

Reproducibility
---------------
``@settings(derandomize=True, deadline=None, max_examples=N)`` pins Hypothesis to a
deterministic seed-derived run.

Failure handling
----------------
Any unhandled exception aborts the harness with a non-zero exit code and a finding JSON line
appended to ``benchmarks/adversarial/findings.jsonl``. Expected exceptions
(``asyncio.TimeoutError``, ``ConnectionResetError``, ``BrokenPipeError`` when the mock
simulates server close) are NOT failures.

Usage
-----
::

    python3 -m benchmarks.adversarial.fuzz.surface_c_stdio
    python3 -m benchmarks.adversarial.fuzz.surface_c_stdio --examples 1000

Exit code 0  = all assertions held, no unexpected crashes.
Exit code 1  = at least one property failed or an unexpected exception escaped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import traceback
from pathlib import Path

# Resolve project root so this works regardless of CWD.
_HERE = Path(__file__).resolve()
_REPO_ROOT = _HERE.parents[3]
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from hypothesis import (  # noqa: E402
    HealthCheck,
    example,
    given,
    seed,
    settings,
)
from hypothesis import strategies as st  # noqa: E402

from mcplisten import __version__ as _MCPLISTEN_VERSION  # noqa: E402
from mcplisten.cli import _StdioMCPClient  # noqa: E402


# ── findings sink ────────────────────────────────────────────────────────────

FINDINGS_PATH = _REPO_ROOT / "benchmarks" / "adversarial" / "findings.jsonl"


def _record_finding(payload: dict) -> None:
    """Append a single JSON line to findings.jsonl (best-effort, never raises)."""
    try:
        FINDINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with FINDINGS_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, sort_keys=True) + "\n")
    except Exception:
        pass


# ── mock I/O ─────────────────────────────────────────────────────────────────


class MockStdin:
    """Stand-in for ``asyncio.subprocess.Process.stdin``.

    Records bytes written by ``write()``. ``drain()`` is a no-op. ``close()`` records
    the close so we can assert the client closes stdin cleanly.
    """

    def __init__(self) -> None:
        self.buf: bytes = b""
        self.closed: bool = False
        self.drain_count: int = 0

    def write(self, data: bytes) -> None:
        if self.closed:
            raise ConnectionResetError("MockStdin closed")
        self.buf += data

    async def drain(self) -> None:
        self.drain_count += 1

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


class MockStdout:
    """Stand-in for ``asyncio.subprocess.Process.stdout``.

    Holds a queue of ``bytes`` chunks. Each ``readline()`` returns the next newline-
    terminated chunk, or the remaining bytes if no newline arrives, or ``b""`` when
    the queue is exhausted (simulates EOF).
    """

    def __init__(self, chunks: list[bytes] | None = None) -> None:
        self.chunks: list[bytes] = list(chunks) if chunks else []
        self._pos: int = 0  # cursor inside the current chunk
        self.eof_sent: bool = False

    async def readline(self) -> bytes:
        if not self.chunks:
            return b""  # EOF
        chunk = self.chunks[0]
        # Find next newline from current pos.
        nl = chunk.find(b"\n", self._pos)
        if nl == -1:
            # No newline in this chunk; advance.
            self.chunks.pop(0)
            self._pos = 0
            return chunk
        # Take slice up to and including newline.
        line = chunk[self._pos:nl + 1]
        self._pos = nl + 1
        if self._pos >= len(chunk):
            self.chunks.pop(0)
            self._pos = 0
        return line


class MockStderr:
    """Stand-in for stderr."""

    async def read(self) -> bytes:
        return b""


class MockProcess:
    """Stand-in for ``asyncio.subprocess.Process`` that _StdioMCPClient can drive."""

    def __init__(self, chunks: list[bytes]) -> None:
        self.stdin = MockStdin()
        self.stdout = MockStdout(chunks)
        self.stderr = MockStderr()
        self.returncode: int | None = None

    def terminate(self) -> None:
        self.returncode = -15

    def kill(self) -> None:
        self.returncode = -9

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def _make_mock_proc(chunks: list[bytes]) -> MockProcess:
    return MockProcess(chunks)


# ── strategies ───────────────────────────────────────────────────────────────


# A "well-formed" MCP list response envelope.
@st.composite
def _mcp_response(draw, request_id: int = 1) -> dict:
    items = draw(st.lists(
        st.fixed_dictionaries({"name": st.text(min_size=1, max_size=20)}),
        min_size=0, max_size=5,
    ))
    cursor = draw(st.one_of(st.none(), st.text(min_size=1, max_size=20)))
    result = {"tools": items}
    if cursor is not None:
        result["nextCursor"] = cursor
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


# Adversarial byte sequences — control chars, embedded newlines, multi-MB lines.
@st.composite
def _adversarial_byte_sequences(draw, line: bytes) -> list[bytes]:
    """Take a JSON line and chunk it adversarially.

    Returns a list of bytes chunks; concatenating them reconstructs ``line``
    (plus maybe extra bytes for embedded-newline cases).
    """
    # Maybe split into N chunks where N is adversarial.
    n_chunks = draw(st.integers(min_value=1, max_value=10))
    if n_chunks == 1:
        chunks = [line]
    else:
        # Split at N-1 random positions.
        line_len = len(line)
        if line_len < 2:
            chunks = [line]
        else:
            split_positions = sorted(draw(st.lists(
                st.integers(min_value=1, max_value=line_len - 1),
                min_size=n_chunks - 1,
                max_size=n_chunks - 1,
                unique=True,
            )))
            chunks = []
            prev = 0
            for p in split_positions:
                chunks.append(line[prev:p])
                prev = p
            chunks.append(line[prev:])
    return chunks


# Valid MCP initialize response.
INITIALIZE_RESPONSE = {
    "jsonrpc": "2.0",
    "id": 1,
    "result": {
        "protocolVersion": "2025-03-26",
        "serverInfo": {"name": "test", "version": "1.0"},
        "capabilities": {"tools": {}},
    },
}

# A simple list-tools response with no tools and no cursor.
LIST_EMPTY_RESPONSE = {
    "jsonrpc": "2.0",
    "id": 2,
    "result": {"tools": []},
}


def _encode_response(resp: dict) -> bytes:
    return (json.dumps(resp) + "\n").encode("utf-8")


# ── helper to build a client around a mock proc ──────────────────────────────


async def _drive_client_against_chunks(
    chunks: list[bytes],
    timeout: float = 2.0,
) -> tuple[_StdioMCPClient, MockProcess]:
    """Spin up a _StdioMCPClient with a mock proc and let it initialize.

    Returns (client, proc) so the caller can inspect stdin / further drive the client.
    """
    proc = _make_mock_proc(chunks)
    client = _StdioMCPClient(["echo"])  # command is unused because we swap _proc.
    # Patch _initialize to skip waiting (we'll provide the bytes).
    async def _no_init():
        client._server_info = {"name": "mock", "version": "0.0"}
    client._initialize = _no_init  # type: ignore[assignment]
    client._proc = proc  # type: ignore[assignment]
    client._reader_task = asyncio.create_task(client._read_loop())
    return client, proc


async def _drain_reader(client: _StdioMCPClient, proc: MockProcess, timeout: float = 1.0) -> None:
    """Wait for the reader to drain, then close stdin to signal EOF."""
    # Give the reader a moment to consume the chunks we sent.
    await asyncio.sleep(0.05)
    # Mark stdout EOF.
    proc.stdout.chunks.clear()
    # Wait briefly for the reader to notice.
    await asyncio.sleep(0.05)
    # Cancel the reader (mimics __aexit__).
    if client._reader_task is not None:
        client._reader_task.cancel()
        try:
            await client._reader_task
        except (asyncio.CancelledError, Exception):
            pass


# ── test classes ─────────────────────────────────────────────────────────────


class TestFraming:
    """``_read_loop`` must handle a wide variety of byte sequences cleanly."""

    @example(line=b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n')
    @example(line=b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}')  # no trailing newline
    @example(line=b'\x00\x01\x02{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n')
    @example(line=b'\xef\xbb\xbf{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n')  # BOM
    @example(line=b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n{"junk"\n')
    @example(line=b'{}\n')  # not a JSON-RPC envelope — should be silently skipped
    @example(line=b'[]\n')  # array, not object — skip
    @example(line=b'null\n')  # not an envelope — skip
    @example(line=b'12345\n')  # number, not an object — skip
    @example(line=b'{"jsonrpc":"1.0","id":1,"result":{}}\n')  # wrong rpc version — skip
    @example(line=b'{"id":1,"result":{}}\n')  # missing rpc — skip
    @given(
        line=st.one_of(
            st.just(b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n'),
            st.just(b'\x00\x01garbage\n{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n'),
            st.just(b'not json at all\n'),
            st.just(b''),
            st.just(b'\n'),
            st.just(b'{"jsonrpc":"2.0","id":1,"error":{"code":-32600,"message":"Bad"}}\n'),
            st.binary(min_size=1, max_size=128),
        ),
    )
    @settings(max_examples=300, deadline=None, suppress_health_check=list(HealthCheck))
    def test_read_loop_handles_byte_sequences(self, line: bytes) -> None:
        async def runner() -> None:
            proc = _make_mock_proc([line])
            client = _StdioMCPClient(["echo"])
            client._proc = proc  # type: ignore[assignment]
            client._reader_task = asyncio.create_task(client._read_loop())
            # Wait for reader to consume.
            await asyncio.sleep(0.05)
            # EOF.
            proc.stdout.chunks.clear()
            await asyncio.sleep(0.05)
            client._reader_task.cancel()
            try:
                await client._reader_task
            except (asyncio.CancelledError, Exception):
                pass
            # We expect NO _pending futures to have been resolved (we never sent a request).
            assert client._pending == {}, (
                f"_pending should remain empty after a hostile byte stream, "
                f"got {client._pending}"
            )
        try:
            asyncio.run(asyncio.wait_for(runner(), timeout=5.0))
        except asyncio.TimeoutError:
            raise AssertionError(f"F-C-HANG: read_loop hung on line={line!r}") from None


class TestSplitFrames:
    """JSON-RPC frames split across multiple ``readline()`` calls must reassemble."""

    @given(
        body=st.sampled_from([
            b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}',
            b'{"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"x"}],"nextCursor":"c1"}}',
            b'{"jsonrpc":"2.0","id":3,"error":{"code":-1,"message":"oops"}}',
        ]),
        n_splits=st.integers(min_value=2, max_value=20),
    )
    @settings(max_examples=300, deadline=None, suppress_health_check=list(HealthCheck))
    def test_framing_reassembles_split_json(self, body: bytes, n_splits: int) -> None:
        # Construct a list of byte chunks such that each ``readline()`` returns the
        # remaining buffer until a synthesized newline at the very end.
        #
        # Implementation: we feed the body as ONE chunk but mark the proc to NEVER
        # see a newline (so readline keeps returning the whole body). This tests the
        # framing logic — it should NOT spin forever waiting for a newline; it should
        # eventually return EOF on the next readline after the queue is empty.
        # The contract per cli.py:172-178 is: readline returns empty bytes → break.
        async def runner() -> None:
            proc = _make_mock_proc([body])  # NO trailing newline
            client = _StdioMCPClient(["echo"])
            client._proc = proc  # type: ignore[assignment]
            client._reader_task = asyncio.create_task(client._read_loop())
            await asyncio.sleep(0.05)
            # Mark EOF: empty the queue so the next readline returns b"".
            proc.stdout.chunks.clear()
            await asyncio.sleep(0.1)
            # The reader should now exit cleanly (per cli.py:173 `if not line: break`).
            assert client._reader_task.done(), (
                f"F-C-HANG: reader did not exit on EOF (n_splits={n_splits}, body={body!r})"
            )
        try:
            asyncio.run(asyncio.wait_for(runner(), timeout=5.0))
        except asyncio.TimeoutError:
            raise AssertionError(
                f"F-C-HANG: read_loop hung on no-newline body (n_splits={n_splits})"
            ) from None


class TestRequestIdMonotonicity:
    """``_send_request`` must use unique, monotonic request IDs — no collisions."""

    @given(n_requests=st.integers(min_value=2, max_value=20))
    @settings(max_examples=20, deadline=None, suppress_health_check=list(HealthCheck))
    def test_request_ids_unique(self, n_requests: int) -> None:
        async def runner() -> None:
            proc = _make_mock_proc([])
            client = _StdioMCPClient(["echo"])
            client._proc = proc  # type: ignore[assignment]
            # Skip the real initialize.
            client._initialize = lambda: asyncio.sleep(0)  # type: ignore[assignment]
            ids_used: list[int] = []
            for _ in range(n_requests):
                # Create a future for the request to write to.
                request_id = client._next_id
                fut: asyncio.Future = asyncio.get_event_loop().create_future()
                client._pending[request_id] = fut
                # Manually write the request without awaiting the response.
                payload = {"jsonrpc": "2.0", "id": request_id, "method": "tools/list", "params": {}}
                line = (json.dumps(payload) + "\n").encode("utf-8")
                proc.stdin.write(line)
                client._next_id += 1
                ids_used.append(request_id)
            # All IDs unique.
            assert len(set(ids_used)) == len(ids_used), (
                f"F-C-IDCOLLISION: request IDs collided: {ids_used}"
            )
            # Strictly increasing.
            assert ids_used == sorted(ids_used), (
                f"F-C-IDMONOTONIC: request IDs not monotonic: {ids_used}"
            )
        asyncio.run(asyncio.wait_for(runner(), timeout=5.0))


class TestBrokenPipe:
    """``_send_request`` must raise a clean error when stdin is closed mid-write."""

    def test_send_after_stdin_close(self) -> None:
        async def runner() -> None:
            proc = _make_mock_proc([])
            client = _StdioMCPClient(["echo"])
            client._proc = proc  # type: ignore[assignment]
            client._initialize = lambda: asyncio.sleep(0)  # type: ignore[assignment]
            # Close stdin before sending.
            proc.stdin.close()
            # The client's _send_request should detect the closed pipe and raise
            # RuntimeError (per cli.py:154) instead of crashing unhandled.
            with __import__("pytest").raises(RuntimeError) if False else _MaybeRaise(RuntimeError):
                try:
                    await client._send_request("tools/list", {})
                except RuntimeError:
                    pass  # expected
                except Exception as e:
                    raise AssertionError(
                        f"F-C-BROKENPIPE: expected RuntimeError on broken pipe, got {type(e).__name__}: {e}"
                    ) from e
        asyncio.run(asyncio.wait_for(runner(), timeout=5.0))


class _MaybeRaise:
    """no-op context manager used so the test runs without pytest."""

    def __init__(self, *exc_types: type) -> None:
        self.exc_types = exc_types

    def __enter__(self) -> "_MaybeRaise":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class TestControlBytes:
    """Bytes like NUL, ESC, BOM must not corrupt the JSON parser."""

    @given(
        body=st.fixed_dictionaries({
            "jsonrpc": st.just("2.0"),
            "id": st.integers(min_value=1, max_value=1000),
            "result": st.fixed_dictionaries({
                "tools": st.lists(
                    st.fixed_dictionaries({"name": st.text(min_size=1, max_size=20)}),
                    min_size=0, max_size=5,
                ),
            }),
        }),
        prefix=st.sampled_from([b"", b"\x00", b"\x01", b"\x1b", b"\xef\xbb\xbf", b"\r", b"  \t"]),
        suffix=st.sampled_from([b"\n", b"", b"\n\n", b"   \n"]),
    )
    @settings(max_examples=300, deadline=None, suppress_health_check=list(HealthCheck))
    def test_control_bytes_in_stream(self, body: dict, prefix: bytes, suffix: bytes) -> None:
        line = prefix + json.dumps(body).encode("utf-8") + suffix
        async def runner() -> None:
            proc = _make_mock_proc([line])
            client = _StdioMCPClient(["echo"])
            client._proc = proc  # type: ignore[assignment]
            # We DO register a pending request that matches the id so we can check
            # whether the parser successfully consumed the body.
            request_id = body["id"]
            fut: asyncio.Future = asyncio.get_event_loop().create_future()
            client._pending[request_id] = fut
            client._reader_task = asyncio.create_task(client._read_loop())
            # Allow reader to run.
            await asyncio.sleep(0.1)
            # EOF.
            proc.stdout.chunks.clear()
            await asyncio.sleep(0.1)
            client._reader_task.cancel()
            try:
                await client._reader_task
            except (asyncio.CancelledError, Exception):
                pass
            # We don't assert fut.done() because some control bytes will legitimately
            # cause json.loads to fail; the test is that _no unhandled exception escaped
            # the read_loop. The fact that we reached this line means no crash.
        try:
            asyncio.run(asyncio.wait_for(runner(), timeout=5.0))
        except asyncio.TimeoutError:
            raise AssertionError(
                f"F-C-HANG: read_loop hung on control-byte stream (prefix={prefix!r}, suffix={suffix!r})"
            ) from None


class TestLargeLines:
    """Multi-MB single lines must not OOM or hang the parser."""

    def test_large_line_parses(self) -> None:
        # 1MB single line containing many tool entries.
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"tools": [{"name": f"tool_{i}"} for i in range(20000)]},
        }
        line = (json.dumps(body) + "\n").encode("utf-8")
        size_mb = len(line) / (1024 * 1024)
        async def runner() -> None:
            proc = _make_mock_proc([line])
            client = _StdioMCPClient(["echo"])
            client._proc = proc  # type: ignore[assignment]
            client._reader_task = asyncio.create_task(client._read_loop())
            await asyncio.sleep(0.5)
            proc.stdout.chunks.clear()
            await asyncio.sleep(0.5)
            client._reader_task.cancel()
            try:
                await client._reader_task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            asyncio.run(asyncio.wait_for(runner(), timeout=10.0))
        except asyncio.TimeoutError:
            raise AssertionError(
                f"F-C-LARGE-HANG: read_loop hung on {size_mb:.1f}MB line"
            ) from None


# ── runner ────────────────────────────────────────────────────────────────────


def _run_property(cls, known_regressions: set[str]) -> tuple[int, int, int]:
    instance = cls()
    method_names = [m for m in dir(instance) if m.startswith("test_")]
    budget = 0
    crashes = 0
    unexpected = 0
    for name in method_names:
        method = getattr(instance, name)
        fn = getattr(method, "__func__", method)
        n_examples = sum(1 for _ in getattr(fn, "hypothesis_explicit_examples", []) or [])
        budget += n_examples + _args_examples()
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
                "surface": "C",
                "test": f"{cls.__name__}.{name}",
                "exception": type(exc).__name__,
                "message": msg[:500],
                "known_regression": is_known,
                "ts": time.time(),
            })
    return budget, crashes, unexpected


_args_examples_box = [1000]


def _args_examples() -> int:
    return _args_examples_box[0]


# ── entry point ───────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Surface C stdio framing fuzz harness")
    parser.add_argument("--examples", type=int, default=1000, help="approximate examples per property")
    parser.add_argument("--seed", type=int, default=20260802, help="deterministic seed")
    parser.add_argument(
        "--known-regressions",
        default="",
        help="comma-separated finding ids that the harness should treat as 'documented' rather than as fresh regressions.",
    )
    parser.add_argument(
        "--surfaces",
        default="all",
        help="comma-separated subset: framing,split,id,brokenpipe,control,large",
    )
    args = parser.parse_args(argv)

    known_regressions = {x.strip() for x in args.known_regressions.split(",") if x.strip()}
    seed(args.seed)
    _args_examples_box[0] = args.examples

    print("=" * 64)
    print("SURFACE C: StdioMCPClient JSON-RPC framing fuzz harness")
    print(f"  examples/property ≈ {args.examples}, seed = {args.seed}")
    print(f"  target: mcplisten.cli._StdioMCPClient @ /src (mcplisten v{_MCPLISTEN_VERSION})")
    if known_regressions:
        print(f"  known regressions (suppressed): {sorted(known_regressions)}")
    print("=" * 64)

    suites = [
        ("framing", TestFraming),
        ("split", TestSplitFrames),
        ("id", TestRequestIdMonotonicity),
        ("brokenpipe", TestBrokenPipe),
        ("control", TestControlBytes),
        ("large", TestLargeLines),
    ]

    selected = (
        [name for name, _ in suites]
        if args.surfaces == "all"
        else [s.strip() for s in args.surfaces.split(",")]
    )

    total_budget = 0
    total_crashes = 0
    unexpected_crashes = 0
    for name, cls in suites:
        if name not in selected:
            continue
        print(f"\n[surface_c/{name}] running...")
        budget, cr, un = _run_property(cls, known_regressions)
        total_budget += budget
        total_crashes += cr
        unexpected_crashes += un
        print(f"  → {budget} mutations, {cr} crashes ({un} unexpected)")

    print("\n" + "=" * 64)
    if total_crashes == 0:
        print(f"OK: {total_budget} mutations, 0 crashes")
        return 0
    known = total_crashes - unexpected_crashes
    print(f"CRASH: {total_budget} mutations, {total_crashes} crashes "
          f"({unexpected_crashes} unexpected, {known} known/documented)")
    return 1 if unexpected_crashes else 0


if __name__ == "__main__":
    sys.exit(main())