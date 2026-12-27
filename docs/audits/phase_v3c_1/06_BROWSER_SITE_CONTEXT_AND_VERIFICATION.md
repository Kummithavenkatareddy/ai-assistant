# Phase V3-C.1 — 06. Browser Site Context and Verification

## 1. Root Cause of Wikipedia → Google Search

`capabilities/browser/tools.py:397` (`browser.search`) defaulted `site` to `"google"` and looked up `SEARCH_TEMPLATES.get(site, SEARCH_TEMPLATES["google"])` without inspecting the user's explicit destination site from the goal or prior `browser.open` URL.

When the planner emitted:
- Step 1: `browser.open("https://en.wikipedia.org/")`
- Step 2: `browser.search(query="python programming")` (missing or defaulted `site="google"`)

`browser.search` silently searched Google instead of Wikipedia!

## 2. Fix Applied (`capabilities/browser/tools.py:397–465`)

- Preserves explicit destination sites from caller goal/context (`extract_explicit_source_site(...)`) and prior `browser.open` URL (`current_url`/`last_url`) when `site` was omitted or defaulted to `"google"`.
- Normalizes subdomain aliases (e.g., `en.wikipedia.org` → `wikipedia`) against `SEARCH_TEMPLATES` (`wikipedia`, `github`, `youtube`, `bing`, `duckduckgo`, `google`).
- For unknown non-Google sites, scopes explicitly via `site:<domain> <query>` rather than silently dropping the site constraint.
- Zero hardcoded `"wikipedia"` or `"python"` task branches in production code.

Verified by `tests/ui/test_v3c1_fixes.py::test_browser_search_site_context_preserved` (`wikipedia` in `SEARCH_TEMPLATES`, `extract_explicit_source_site("open wikipedia and search for python programming") == "wikipedia"`, `extract_explicit_source_site("search github for pytest") == "github"`).
