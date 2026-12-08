# Phase 9R-C5 BaseTool Template Migration Report

**Phase:** 9R-C5.2  
**Target Module:** [execution/tools/base.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/base.py)  
**Grandfathered Overrides Remaining:** **`0 / 21`** (`REVIEWED_BASETOOL_EXECUTE_ALLOWLIST = {}`)

---

## 1. Template Method Architecture & Bypass Prevention

All runtime tools now execute strictly through [BaseTool.execute](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/base.py), which enforces:
1. Fail-closed rejection of caller-supplied `"confirmed"` or `"_confirmed"` flags (`SecurityViolationError`).
2. Sensitivity evaluation (`is_sensitive(params)`) and capability presence (`MissingExecutionCapabilityError`).
3. Cryptographic SHA-256 canonical argument digest binding & `ExecutionCapability` verification via `CapabilitySigner.verify_capability(...)`.
4. Safe dispatch to subclass `_do_execute(...)`.
5. Deterministic single-use capability consumption in the `finally:` block.

In addition, [BaseTool.__init_subclass__](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/base.py) now explicitly rejects subclasses defining **both** `execute` and `_do_execute` with `TypeError` at class definition time so callers cannot shadow `BaseTool.execute` while implementing `_do_execute`.

Production AST scan confirms `_do_execute` is invoked nowhere outside [execution/tools/base.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/base.py).

---

## 2. All 21 Migrated Adapter Classes

| # | Adapter File | Class Name | New Method | Permission Profile |
| --- | --- | --- | --- | --- |
| 1 | `execution/adapters/antigravity.py` | `AntigravityStatusTool` | `_do_execute` | `READ_ONLY` |
| 2 | `execution/adapters/browser.py` | `BrowserOpenTool` | `_do_execute` | `SAFE_WRITE` |
| 3 | `execution/adapters/browser.py` | `BrowserSearchTool` | `_do_execute` | `SAFE_WRITE` |
| 4 | `execution/adapters/browser.py` | `GenericBrowserAutomationTool` | `_do_execute` | `SAFE_WRITE` |
| 5 | `execution/adapters/browser.py` | `BrowserBusSearchTool` | `_do_execute` | `SAFE_WRITE` |
| 6 | `execution/adapters/browser.py` | `BrowserExtractResultsTool` | `_do_execute` | `READ_ONLY` |
| 7 | `execution/adapters/browser.py` | `BrowserClickTool` | `_do_execute` | `SAFE_WRITE` |
| 8 | `execution/adapters/browser.py` | `BrowserTypeTool` | `_do_execute` | `SAFE_WRITE` |
| 9 | `execution/adapters/browser.py` | `BrowserSelectTool` | `_do_execute` | `SAFE_WRITE` |
| 10 | `execution/adapters/desktop.py` | `DesktopOpenAppTool` | `_do_execute` | `SAFE_WRITE` |
| 11 | `execution/adapters/desktop.py` | `DesktopWindowControlTool` | `_do_execute` | `SAFE_WRITE` |
| 12 | `execution/adapters/desktop.py` | `DesktopMediaControlTool` | `_do_execute` | `SAFE_WRITE` |
| 13 | `execution/adapters/spotify.py` | `SpotifySearchTool` | `_do_execute` | `SAFE_WRITE` |
| 14 | `execution/adapters/spotify.py` | `SpotifySelectResultTool` | `_do_execute` | `READ_ONLY` |
| 15 | `execution/adapters/spotify.py` | `SpotifyPlayTool` | `_do_execute` | `SAFE_WRITE` |
| 16 | `execution/adapters/spotify.py` | `SpotifyShortcutTool` | `_do_execute` | `SAFE_WRITE` |
| 17 | `execution/adapters/vscode.py` | `VSCodeOpenWorkspaceTool` | `_do_execute` | `SAFE_WRITE` |
| 18 | `execution/adapters/vscode.py` | `VSCodeGetStatusTool` | `_do_execute` | `READ_ONLY` |
| 19 | `execution/adapters/weather.py` | `WeatherQueryTool` | `_do_execute` | `READ_ONLY` |
| 20 | `execution/adapters/whatsapp.py` | `WhatsAppSearchContactTool` | `_do_execute` | `READ_ONLY` |
| 21 | `execution/adapters/whatsapp.py` | `WhatsAppReadMessagesTool` | `_do_execute` | `READ_ONLY` |

Verified by [test_phase9r_c5_basetool_template.py](file:///c:/Users/kvred/projects/ai-assistant/tests/execution/test_phase9r_c5_basetool_template.py) (`5 passed`), `test_basetool_subclasses_do_not_introduce_new_execute_overrides`, and guarded probe scenarios `S05`–`S13`.
