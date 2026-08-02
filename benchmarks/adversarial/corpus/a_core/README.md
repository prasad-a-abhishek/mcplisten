# Surface A — Core Pagination Drain Seed Corpus

Each file is a JSON document representing a valid / adversarial input that the `_extract_cursor`, `_extract_items`, `_to_camel`, `list_all`, sync wrappers, `_fetch_page`, and `_get_lock` functions are expected to handle.

## Files

### Happy path
- `happy_path_single_page.json` — one page, no cursor (terminates immediately).
- `happy_path_three_pages.json` — well-formed three-page drain (cursor strings, then null).

### Edge cases (from VULN_AUDIT.md)
- `edge_empty_response.json` — `{}` (no items key, no cursor → both yield `[]` / `None`).
- `edge_none_items.json` — `{"tools": None}` (F-A3 scenario post-fix).
- `edge_none_cursor.json` — `{"tools": [...], "nextCursor": None}` (terminates).
- `edge_string_items.json` — `{"tools": "abc"}` (F-A5 regression: must NOT split to chars).
- `edge_string_as_items_resource.json` — `{"resources": "abc"}` (F-A5 on resources key).
- `edge_string_as_items_prompts.json` — `{"prompts": "abc"}` (F-A5 on prompts key).
- `edge_string_as_items_templates.json` — `{"resourceTemplates": "abc"}` (F-A5 on templates key).
- `edge_int_cursor.json` — `{"nextCursor": 0}` (F-A4 scenario post-fix: int → None).
- `edge_list_cursor.json` — `{"nextCursor": []}` (F-A1 scenario post-fix: list → None).
- `edge_dict_cursor.json` — `{"nextCursor": {}}` (F-A1: dict → None).
- `edge_bool_cursor.json` — `{"nextCursor": true}` (F-A1: bool → None).
- `edge_bytes_cursor.json` — `{"nextCursor": "AAAA"}` (binary-like string → None per fix; non-string bytes → None).
- `edge_empty_string_cursor.json` — `{"nextCursor": ""}` (empty string — does NOT terminate, may infinite-drain).
- `edge_camel_variants.json` — checks `nextCursor` vs `next_cursor` camel/snake variations.

### Boundary values (raw primitives per spec)
- `boundary_empty_dict.json` — `{}`.
- `boundary_empty_tools.json` — `{"tools": []}` (empty list is valid).
- `boundary_one_tool.json` — `{"tools": [{"name": "x"}]}` (1-item).
- `boundary_max_int_cursor.json` — `{"nextCursor": 9223372036854775807}` (max int64).
- `boundary_min_int_cursor.json` — `{"nextCursor": -9223372036854775808}` (min int64).
- `boundary_one_byte_cursor.json` — `{"nextCursor": "a"}` (1-byte cursor string).
- `boundary_long_cursor.json` — `{"nextCursor": "<4096 chars>"}` (boundary string length).
- `boundary_inf_cursor.json` — Note: JSON has no NaN/Inf, but the property `nextCursor` field in malformed-input dict can be `Infinity` (Python float). Hypothesis still generates these as primitives.

### Malformed inputs (spec says SHOULD be rejected)
- `malformed_string_items.json` — `{"tools": "notalist"}` (F-A5 regression).
- `malformed_int_items.json` — `{"tools": 42}` (int instead of list → must return []).
- `malformed_dict_items.json` — `{"tools": {"a": 1}}` (dict instead of list → must return []).
- `malformed_bool_items.json` — `{"tools": true}` (bool → must return []).
- `malformed_null_items.json` — `{"tools": null}` (null → must return []).
- `malformed_mixed_keys.json` — both `tools` and `nextCursor` have wrong types simultaneously.

### Regression corpus (from prior fuzz crashes in findings.jsonl)
- `regression_F-A5_string_split.json` — `{"tools": "00"}` (F-A5 regression: '00' → ['0','0']).
- `regression_F-A5_abc_split.json` — `{"tools": "abc"}` (F-A5 regression: 'abc' → ['a','b','c']).
- `regression_F-A5_numeric_string.json` — `{"tools": "12345"}` (F-A5: numeric string).
- `regression_F-A6_lock_leak_input.json` — page sequence that grows `_locks` dict.
- `regression_F-A2_drain_ki.json` — `_fetch_page` raises `KeyboardInterrupt` mid-drain.

### Unicode / encoding
- `unicode_emoji.json` — `{"tools": [{"name": "🔧"}]}` (4-byte UTF-8).
- `unicode_cjk.json` — `{"tools": [{"name": "工具"}]}` (CJK).
- `unicode_rtl.json` — `{"tools": [{"name": "العربية"}]}` (RTL).
- `unicode_combining.json` — `{"tools": [{"name": "café"}]}` (combining marks).
- `unicode_nul_in_string.json` — `{"tools": [{"name": "abc\u0000def"}]}` (NUL in string).
