# Changelog

All notable changes to this project will be documented in this file.

## 0.1.0 — 2026-08-02 — initial release

### Added
- `list_all_tools(client)` — async helper to drain all pages from `Client.list_tools()`
- `list_all_resources(client)` — async helper for `list_resources()`
- `list_all_prompts(client)` — async helper for `list_prompts()`
- `list_all_resource_templates(client)` — async helper for `list_resource_templates()`
- `list_all(client, method, items_key)` — generic drain helper
- `list_all_tools_sync(client)` — sync wrapper for `SyncMCPClient`
- `list_all_resources_sync(client)` — sync wrapper
- `list_all_prompts_sync(client)` — sync wrapper
- `list_all_resource_templates_sync(client)` — sync wrapper
- CLI: `mcplisten list-tools`, `list-resources`, `list-prompts`, `list-resource-templates`
- Full type annotations and `.pyi` stubs
- Zero-dependency pure-stdlib implementation
