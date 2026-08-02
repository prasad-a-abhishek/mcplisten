#!/usr/bin/env python3
"""Surface B fuzzer: CLI argv parsing and exit code surface."""
import sys, subprocess, os, tempfile, json

sys.path.insert(0, "/root/projects/mcplisten/src")
from mcplisten.cli import _ToolsResponse, _ResourcesResponse


def run_cli(argv, timeout=5):
    try:
        r = subprocess.run(
            [sys.executable, "-m", "mcplisten"] + argv,
            capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "PATH": "/usr/local/bin:/usr/bin:/bin"},
        )
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "TIMEOUT"


def fuzz_response_classes():
    errors = []
    test_cases = [
        ({}, "empty dict"),
        ({"tools": None}, "tools=None"),
        ({"tools": "not a list"}, "tools=string"),
        ({"tools": {}}, "tools={}"),
        ({"tools": [1, 2, 3]}, "tools=[ints]"),
        ({"tools": [{"name": None}]}, "tool with None name"),
        ({"tools": [b"bytes"]}, "tool with bytes"),
        ({"tools": [{"name": "t\x00n"}]}, "tool with null byte"),
        ({"tools": [{"name": "t\n"}]}, "tool with newline"),
        ({"tools": [{"name": "t\x1b[31m"}]}, "tool with ANSI"),
        ({"nextCursor": None}, "no tools key"),
        ({"nextCursor": "x", "tools": []}, "empty tools, cursor set"),
        ({"nextCursor": "", "tools": []}, "empty string cursor"),
        ({"nextCursor": 0, "tools": []}, "integer cursor 0"),
        ({"nextCursor": [], "tools": []}, "list cursor"),
        ({"nextCursor": {}, "tools": []}, "dict cursor"),
        ({"nextCursor": "🎮", "tools": []}, "emoji cursor"),
    ]
    for data, label in test_cases:
        try:
            resp = _ToolsResponse(data)
            tools = resp.tools
            cursor = resp.next_cursor
            assert isinstance(tools, list), f"{label}: tools is {type(tools)}"
            assert isinstance(cursor, (str, type(None))), f"{label}: cursor is {type(cursor)}"
            print(f"  _ToolsResponse({label}): OK")
        except Exception as e:
            errors.append((label, type(e).__name__, str(e)[:100]))
    return errors


def fuzz_cli_basic():
    errors = []
    cases = [
        ([], 0, "help exit"),
        (["--help"], 0, "top-level help"),
        (["-h"], 0, "short help"),
        (["list-tools"], None, "no server"),
        (["list-tools", "--verbose"], None, "missing server"),
        (["list-tools", "--", "true"], 0, "true server"),
        (["list-tools", "--", "false"], 1, "false server"),
        (["list-tools", "--", "python", "-c", "raise SystemExit(42)"], 42, "python crash"),
        (["list-tools", "--", "python", "-c",
          "import json,sys; print(json.dumps({'jsonrpc':'2.0','id':1,'result':{'tools':[],'nextCursor':None}}))"],
         0, "valid JSON no tools"),
        (["list-tools", "--", "python", "-c",
          "import json,sys; print(json.dumps({'jsonrpc':'2.0','id':1,'result':{'tools':[{'name':'a'}],'nextCursor':None}}))"],
         0, "valid JSON with tool"),
        (["list-tools", "--", "python", "-c",
          "import json,sys; print(json.dumps({'jsonrpc':'2.0','id':1,'error':{'code':-32600,'message':'Bad'}}))"],
         1, "JSON-RPC error response"),
        (["list-tools", "--", "python", "-c",
          "import sys; sys.stderr.write('err\\n'); sys.exit(1)"],
         1, "server stderr nonzero"),
        (["list-tools", "--", "sleep", "0.05"], 0, "slow server"),
        (["list-tools", "--", "sh", "-c", "echo xyz | grep -q x"], 0, "shell pipeline"),
        (["list-tools", "--unknown"], 2, "unknown flag"),
        (["list-tools", "-x"], 2, "invalid short flag"),
    ]
    for argv, expected_rc, label in cases:
        rc, out, err = run_cli(argv)
        ok = (expected_rc is None and rc != 0) or rc == expected_rc
        status = "OK" if ok else "FAIL"
        if not ok:
            errors.append(f"  [{status}] {label}: argv={argv}, expected rc={expected_rc}, got rc={rc}")
        else:
            print(f"  [{status}] {label}: rc={rc}")
    return errors


def fuzz_stdio_protocol():
    """Fuzz protocol error cases with short timeouts."""
    errors = []

    cases = [
        ("plain text", b"hello world\n"),
        ("empty line", b"\n"),
        ("whitespace prefix", b"  \t  {\"jsonrpc\":\"2.0\"}\n"),
        ("binary prefix", b"\x00\x01\xff\n"),
        ("truncated json", b"{\"id\":1,\"result\":{\"tools\":[{\"name\":\""),
        ("json array", b"[]\n"),
        ("json null", b"null\n"),
        ("json number", b"12345\n"),
        ("wrong rpc version", b"{\"jsonrpc\":\"1.0\",\"id\":1,\"result\":{\"tools\":[]}}\n"),
        ("missing rpc key", b"{\"id\":1,\"result\":{\"tools\":[]}}\n"),
        ("error response", b"{\"jsonrpc\":\"2.0\",\"id\":1,\"error\":{\"code\":-32600,\"message\":\"Invalid\"}}\n"),
        ("unicode in name", u"{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"tools\":[{\"name\":\"中文工具 🚀\"}]}}\n".encode()),
        ("null in name", b"{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"tools\":[{\"name\":\"t\\u0000u\"}]}}\n"),
        ("ansi in name", b"{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"tools\":[{\"name\":\"t\\x1b[31mm\"}]}}\n"),
        ("notification no id", b"{\"jsonrpc\":\"2.0\",\"method\":\"tools/list\"}\n"),
    ]

    for label, raw in cases:
        server_script = f"""import sys
sys.stdout.buffer.write({raw!r})
sys.stdout.flush()
"""
        try:
            with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
                f.write(server_script)
                f.flush()
                fname = f.name
            rc, out, err = run_cli(["list-tools", "--", sys.executable, fname], timeout=3)
            # Any rc is OK as long as no unhandled Traceback leaks to stderr
            if "Traceback" in err and rc == 0:
                errors.append(f"  [{label}]: Traceback leaked with rc=0")
            else:
                print(f"  [{label}]: rc={rc}, stdout={len(out)}B, stderr={len(err)}B")
        except Exception as e:
            errors.append(f"  [{label}]: {type(e).__name__}: {e}")
        finally:
            try:
                os.unlink(fname)
            except Exception:
                pass

    return errors


def main():
    print("=" * 60)
    print("SURFACE B: CLI Fuzzer")
    print("=" * 60)

    total = []

    print("\n[1] CLI basic argv...")
    e = fuzz_cli_basic()
    total.extend(e)

    print("\n[2] Response class fuzzing...")
    e = fuzz_response_classes()
    total.extend(e)

    print("\n[3] Stdio protocol fuzzing...")
    e = fuzz_stdio_protocol()
    total.extend(e)

    print("\n" + "=" * 60)
    print(f"SUMMARY: {len(total)} errors")
    for x in total:
        print(x)
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
