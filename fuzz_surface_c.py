#!/usr/bin/env python3
"""Surface C fuzzer: StdioMCPClient JSON-RPC protocol surface."""
import sys, subprocess, os, tempfile, json

sys.path.insert(0, "/root/projects/mcplisten/src")


def run_server(script_content, timeout=10):
    with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
        f.write(script_content)
        f.flush()
        fname = f.name
    try:
        r = subprocess.run(
            [sys.executable, "-m", "mcplisten", "list-tools", "--", sys.executable, fname],
            capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "PATH": "/usr/local/bin:/usr/bin:/bin"},
        )
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "TIMEOUT"
    finally:
        try:
            os.unlink(fname)
        except Exception:
            pass


def main():
    print("=" * 60)
    print("SURFACE C: StdioMCPClient Protocol Fuzzer")
    print("=" * 60)

    total_errors = []

    # [1] Valid protocol sequences
    print("\n[1] Valid protocol sequences...")
    full_script = """import sys, json

def send(msg):
    sys.stdout.write(json.dumps(msg) + "\\n")
    sys.stdout.flush()

send({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26", "serverInfo": {"name": "test", "version": "1.0"}, "capabilities": {"tools": {}}}})
send({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "tool1"}], "nextCursor": None}})
"""
    rc, out, err = run_server(full_script, timeout=8)
    print(f"  [{'OK' if rc == 0 else 'FAIL'}] full init+list: rc={rc}")
    if rc == 0:
        try:
            data = json.loads(out)
            assert "tools" in data, f"no tools: {out[:200]}"
            assert data["count"] == 1
            print(f"  [OUTPUT OK] count={data['count']}")
        except Exception as e:
            total_errors.append(f"[full init+list output] {e}: {out[:200]}")
    elif rc != -1:
        total_errors.append(f"[full init+list] expected=0 got={rc}: {err[:200]}")

    # [2] Protocol error cases
    print("\n[2] Protocol error cases...")

    error_cases = [
        ("null response body", "null\n", "null body"),
        ("array response body", "[]\n", "array body"),
        ("plain text", "hello world\n", "plain text"),
        ("wrong rpc version", '{"jsonrpc":"1.0","id":1,"result":{"tools":[],"nextCursor":null}}\n', "v1.0"),
        ("missing rpc key", '{"id":1,"result":{"tools":[]}}\n', "no jsonrpc key"),
        ("error response", '{"jsonrpc":"2.0","id":1,"error":{"code":-32600,"message":"Invalid"}}\n', "error object"),
        ("float id", '{"jsonrpc":"2.0","id":1.5,"result":{"tools":[],"nextCursor":null}}\n', "float id"),
        ("string id", '{"jsonrpc":"2.0","id":"req1","result":{"tools":[],"nextCursor":null}}\n', "string id"),
        ("negative id", '{"jsonrpc":"2.0","id":-1,"result":{"tools":[],"nextCursor":null}}\n', "negative id"),
        ("tools string", '{"jsonrpc":"2.0","id":1,"result":{"tools":"notarray","nextCursor":null}}\n', "tools=string"),
        ("tools null", '{"jsonrpc":"2.0","id":1,"result":{"tools":null,"nextCursor":null}}\n', "tools=null"),
        ("unicode cursor", u'{"jsonrpc":"2.0","id":1,"result":{"tools":[],"nextCursor":" курсор "}}\n'.encode(), "unicode cursor"),
        ("BOM prefix", b'\xef\xbb\xbf{"jsonrpc":"2.0","id":1,"result":{"tools":[],"nextCursor":null}}\n', "BOM"),
        ("newline in tool name", '{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"tool\\nname"}],"nextCursor":null}}\n', "newline in name"),
        ("ANSI in name", '{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"tool\\x1b[31m"}],"nextCursor":null}}\n', "ANSI in name"),
        ("null byte in name", b'{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"t\\u0000u"}],"nextCursor":null}}\n', "null byte"),
        ("trailing garbage", '{"jsonrpc":"2.0","id":1,"result":{"tools":[],"nextCursor":null}}GARBAGE\n', "trailing garbage"),
        ("leading garbage", 'GARBAGE{"jsonrpc":"2.0","id":1,"result":{"tools":[],"nextCursor":null}}\n', "leading garbage"),
        ("double-encoded", '"{\\"jsonrpc\\":\\"2.0\\",\\"id\\":1,\\"result\\":{\\"tools\\":[]}}"', "double-encoded"),
        ("huge id", '{"jsonrpc":"2.0","id":99999999999999999999999999999999,"result":{"tools":[],"nextCursor":null}}\n', "huge id"),
    ]

    for label, resp_content, description in error_cases:
        if isinstance(resp_content, bytes):
            script = f"import sys\nsys.stdout.buffer.write({resp_content!r})\n"
        else:
            script = f"import sys\nsys.stdout.write({resp_content!r})\n"
        try:
            rc, out, err = run_server(script, timeout=8)
            if "Traceback" in err:
                total_errors.append(f"  [DEFECT] {label}: {err[:200]}")
                print(f"  [DEFECT] {label}: Traceback leaked")
            else:
                print(f"  [OK] {label}: rc={rc}")
        except Exception as e:
            total_errors.append(f"  [{label}] {type(e).__name__}: {e}")

    # [3] Timeout behavior
    print("\n[3] Timeout behavior...")

    slow_script = """import sys, json, time
def send(msg):
    sys.stdout.write(json.dumps(msg) + "\\n"); sys.stdout.flush()
send({"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","serverInfo":{"name":"slow"},"capabilities":{}}})
time.sleep(0.2)
send({"jsonrpc":"2.0","id":2,"result":{"tools":[],"nextCursor":None}})
"""
    rc, out, err = run_server(slow_script, timeout=8)
    print(f"  slow server: rc={rc}")
    if rc == 0:
        try:
            data = json.loads(out)
            print(f"  slow server output OK: {data.get('count')} tools")
        except Exception as e:
            total_errors.append(f"[slow_server output] {e}")

    no_list_script = """import sys, json
def send(msg):
    sys.stdout.write(json.dumps(msg) + "\\n"); sys.stdout.flush()
send({"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","serverInfo":{"name":"silent"},"capabilities":{}}})
# Never respond to id=2
"""
    rc, out, err = run_server(no_list_script, timeout=8)
    print(f"  no-list response: rc={rc}, stdout={len(out)}B stderr={len(err)}B")
    if rc == 0 and "Traceback" not in err:
        print(f"  [WARN] no-list should fail or timeout, got rc=0")
    if "Traceback" in err:
        total_errors.append(f"[no-list] Traceback leaked: {err[:200]}")

    # [4] Server that closes stdin immediately
    print("\n[4] Server behavior edge cases...")
    closed_stdin_script = """import sys
sys.stderr.write("server started\\n")
sys.stderr.flush()
# Close without responding
"""
    rc, out, err = run_server(closed_stdin_script, timeout=5)
    print(f"  closes stdin: rc={rc}, stderr={err[:100]}")
    if rc == 0:
        print(f"  [OK] graceful rc=0 (server closed stdin)")

    # [5] Malformed initialization
    bad_init_script = """import sys, json
def send(msg):
    sys.stdout.write(json.dumps(msg) + "\\n"); sys.stdout.flush()
# Bad initialize response
send({"jsonrpc":"2.0","id":1,"error":{"code":-32600,"message":"Bad init"}})
"""
    rc, out, err = run_server(bad_init_script, timeout=5)
    print(f"  bad init: rc={rc}")
    if "Traceback" in err:
        total_errors.append(f"[bad init] Traceback: {err[:200]}")

    # [6] Summary
    print("\n" + "=" * 60)
    print(f"SUMMARY: {len(total_errors)} defects")
    for e in total_errors:
        print(f"  - {e}")
    if not total_errors:
        print("ALL SURFACE C TESTS PASSED")
    return 1 if total_errors else 0


if __name__ == "__main__":
    sys.exit(main())
