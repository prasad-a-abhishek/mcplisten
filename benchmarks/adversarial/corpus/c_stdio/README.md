# Surface C — StdioMCPClient JSON-RPC Framing Seed Corpus

Byte sequences the `_read_loop` / `_send_request` / `_send_notification` / `_initialize` code paths are expected to handle.

## Files (`.jsonl` / `.txt`)
- `frame_valid.jsonl` — one well-formed JSON-RPC response.
- `frame_invalid_truncated.jsonl` — mid-JSON truncated.
- `frame_invalid_garbage.jsonl` — non-JSON bytes.
- `frame_empty.jsonl` — empty stream.
- `frame_null_id.jsonl` / `frame_negative_id.jsonl` / `frame_string_id.jsonl` — id field non-int.
- `frame_missing_id.jsonl` — no id field.
- `frame_duplicate_id.jsonl` — same id twice.
- `frame_notify.jsonl` — server-side notification (no id, no result).
- `frame_error.jsonl` — error instead of result.
- `frame_long_line.jsonl` — 5 tool entries.
- `frame_split_string.jsonl` — string with embedded escape.
- `frame_unicode_emoji.jsonl` / `frame_unicode_cjk.jsonl` — UTF-8 multi-byte.
- `frame_null_byte.jsonl` — NUL byte in tool name.
- `frame_embedded_newline.jsonl` — raw newline in JSON string (would split the frame).
- `frame_embedded_escaped_newline.jsonl` — `\n` escape in JSON string.
- `frame_bom.jsonl` — UTF-8 BOM prefix (BOM written to a separate file `bom_prefix.bin`).
- `frame_max_int_id.jsonl` / `frame_min_int_id.jsonl` — id at int64 boundaries.
- `frame_array_result.jsonl` — result is array, not object.
- `frame_string_result.jsonl` — result is string.
- `frame_null_result.jsonl` — result is null.
- `frame_crlf.jsonl` — CRLF line ending.
- `frame_two_lines.jsonl` — two JSON lines back-to-back.
- `frame_three_lines.jsonl` — three JSON lines.
- `frame_2kb.jsonl` — 2KB line.
- `frame_1mb.jsonl` — ~0.6 MB single line (multi-MB boundary).
- `frame_split_chunks.txt` — single JSON line split across two chunks (for split-framing test).

## Plus a binary file
- `frame_bom_prefix.bin` — UTF-8 BOM bytes `EF BB BF` followed by a valid envelope.

## Usage
The Hypothesis harness in `surface_c_stdio.py` requires MockStdout / MockStdin / MockProcess
substitutes — it does NOT consume the corpus files directly. The corpus files are committed
primarily as documentation of envelope shapes the harness is expected to digest; they serve
as a manual repro kit if a regression is suspected.
