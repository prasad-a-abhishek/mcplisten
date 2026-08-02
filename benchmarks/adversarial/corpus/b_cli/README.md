# Surface B — CLI argv / JSON-RPC result Seed Corpus

Two flavors of seed corpus for `mcplisten.cli`:

## Argv files (`.txt`)
- `argv_happy_path.txt` — `list-tools -- echo`.
- `argv_verbose.txt` — `list-tools --verbose -- echo`.
- `argv_help.txt` — `--help` (argparse rejects, exits 0).
- `argv_unknown_subcommand.txt` — bogus subcommand.
- `argv_no_args.txt` — empty (no args).
- `argv_long_token.txt` — 1KB+ server token.
- `argv_unicode.txt` — CJK + emoji server token.
- `argv_nul_in_argv.txt` — NUL byte in argv (rare, may not be a path Python accepts, but tests the parser).
- `argv_list_resources.txt`, `argv_list_prompts.txt`, `argv_list_resource_templates.txt` — one per subcommand.
- `argv_unknown_flag.txt` — `--unknown-flag`.
- `argv_empty_string_server.txt` — `list-tools --` (no server given).
- `argv_many_extra_args.txt` — 4+ extra args after `--`.
- `argv_dash_dash_no_sep.txt` — `list-tools echo` (no `--` separator).

## Result dict files (`.json`)
- `result_happy_path.json` — valid tools list.
- `result_string_tools.json` — `{"tools": "abc"}` (F-A5 / F-B-CLI-INTTOOLS clone).
- `result_int_tools.json` — `{"tools": 42}` (F-B-CLI-INTTOOLS regression).
- `result_null_tools.json` — `{"tools": null}`.
- `result_dict_tools.json` — `{"tools": {"a": 1}}`.
- `result_bool_tools.json` — `{"tools": true}`.
- `result_int_cursor.json` — non-string cursor.
- `result_list_cursor.json` — list cursor.
- `result_dict_cursor.json` — dict cursor.
- `result_empty.json` — `{}`.
- `result_resources_string.json` / `result_prompts_string.json` / `result_templates_string.json` — F-A5 across all 4 response classes.
- `result_unicode_tools.json` — emoji + CJK + combining marks.
- `result_nested_junk.json` — nested structure with junk keys.
- `result_max_int_cursor.json` — cursor is int64 max.
- `result_empty_string_cursor.json` — empty cursor.
- `result_regression_F-B-CLI-INTTOOLS.json` — exact regression reproducer.
- `result_regression_F-B-HANG_echo.json` — exact regression reproducer.

## Usage
The Hypothesis harness in `surface_b_cli.py` is a property-based fuzzer; it generates
random argv lists and result dicts. The corpus files here are committed primarily as
documentation + manual regression fixtures — they document the input shapes the
harness is expected to handle, and they can be replayed by hand if a regression is
suspected.
