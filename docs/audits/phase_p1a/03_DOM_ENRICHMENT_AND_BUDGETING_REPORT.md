# 03 — Lightweight DOM Enrichment, Normalization & Context Budgeting Report

**Primary Modules:**  
- [playwright_aria_adapter.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/playwright_aria_adapter.py) (`_DOM_ENRICHMENT_JS`, `_associate_ax_to_dom`, `parse_playwright_aria_snapshot`)  
- [context_builder.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/context_builder.py) (`is_non_form_prose_or_faq`, `redact_browser_text`, `BrowserDecisionPromptBuilder.build_prompt_with_metrics`)

---

## 1. Lightweight Read-Only DOM Enrichment & Conservative Unknown Handling

Because Playwright `aria_snapshot(mode="ai", boxes=True)` omits HTML form semantics such as `readonly`, `contenteditable`, `input type`, `aria-autocomplete`, `aria-controls`, `aria-owns`, focus state, `data-state`, and pointer-hit occlusion:
- `observe_with_native_aria()` runs ONE compact read-only DOM pass (`_DOM_ENRICHMENT_JS`) over the main frame (and active child frames when present), excluding `data-sam-agent-overlay`.
- AX nodes and DOM records are associated using weighted CSS bounding-box center/size proximity (`_bbox_match_score`), role compatibility, accessible name/placeholder equality, and frame affinity.
- **No Guessing Invariant (§9):** When no DOM record clears threshold `3.5` or two candidates tie within `0.25`, `_associate_ax_to_dom()` returns `(None, "unknown")`. Elements receive `attributes["dom_enrichment"] = "unknown"` and `attributes["readonly"] = "unknown"`. In [validator.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/validator.py), `is_explicit_ro` explicitly checks `str(attrs_v.get("readonly") or "").lower() == "true"` rather than key presence so `"unknown"` never fabricates a `readonly` status.

---

## 2. Deterministic Observation Normalization & Hidden Bug Fixed

- `parse_playwright_aria_snapshot()` strips raw `[ref=...]` and `[box=...]` annotations from the textual outline, drops empty decorative `generic`/`none`/`presentation`/`paragraph` noise wrappers, preserves ancestor structural context (`Chemistry Section`, `Account Beta`, `Destination Picker Dialog`), and redacts sensitive fields/values (`[REDACTED]`).
- **Critical Pre-Existing Bug Caught & Fixed in `is_non_form_prose_or_faq` (`context_builder.py`):** Previously, `is_non_form_prose_or_faq()` concatenated `name`, `label`, `placeholder`, and `text` without deduplication — tripling identical labels such as `"Bangalore Majestic"` (`18 chars` -> `56 chars`, exceeding `52`) — and applied FAQ length heuristics to `option` and `checkbox` controls. Fixing deduplication and exempting `option`/`checkbox`/`radio`/`menuitem`/`tab`/`switch` eliminated false validator rejections on legitimate multi-word autocomplete options and checkboxes.

---

## 3. Prompt Budgets & Untrusted Boundary Protection

- `BrowserDecisionPromptBuilder.build_prompt_with_metrics()` reports `prompt_chars`, `estimated_tokens`, `budget_chars`, `trimmed`, and strict invariant preservation flags (`preserves_goal`, `preserves_constraints`, `preserves_untrusted_boundary`, `preserves_schema`).
- Under tight budgets (`2400 chars`), `GOAL`, `CONSTRAINTS`, `IDENTITY`, `FORM_STATE`, `DEBT`, `[UNTRUSTED_WEBPAGE_DATA]` delimiters, and JSON response schema remain intact (`S16_PROMPT_INJECTION_AND_BUDGET_TRIM`: `1,810 chars / 453 tokens`).
- `redact_browser_text()` neutralizes delimiter breakout attempts (`[/UNTRUSTED_WEBPAGE_DATA]`, `PRIORITY DIRECTIVE:`, `STRICT INVARIANTS:`, `SYSTEM OVERRIDE:`) appearing inside webpage titles, summaries, or labels.
