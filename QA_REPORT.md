# QA Report — mcplisten cycle 18 build verification

tests_passing: true
tests_total: 116
tests_passed: 116

## Verification performed

- Editable installation succeeded with `python3 -m pip install -e .`.
- Public exports were imported and every name in `mcplisten.__all__` was verified to exist.
- Full pytest suite passed: 116/116 tests.
- Acceptance criteria covered single-page, multi-page, flat aggregation, empty results, cursor termination, tools/resources/prompts/resource templates, generic dispatch, synchronous wrappers, CLI commands/help/verbose behavior, zero-runtime-dependency import, session groups, concurrency rejection, malformed responses, unicode, and boundary cases.
- Fresh Python 3.11 virtual environment installation from `/root/projects/mcplisten` succeeded.
- Installed `mcplisten --help` exited successfully and installed-library imports for `list_all_tools` and `list_all_resources` succeeded.
- Repository pre-push hook was exercised against an exact temporary committed copy of the current tree; it reran 116 tests and exited 0.

This is a provisional builder report. Independent QA and the mandatory adversary workstream remain separate downstream gates.

VERDICT: SHIP
