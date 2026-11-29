# Phase 9R-C8 Test, Probe & Verification Report

**Phase:** `9R-C8`
**All results below were recorded strictly AFTER the final edit (`tests/capabilities/test_phase9r_c8_capabilities.py`).**

---

## 1. Full Offline Backend Regression Suite (`pytest`)

- **Command:**
  ```powershell
  $env:TESTING='1'; .\agent\Scripts\python.exe -m pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" --junitxml=scratch/pytest_9rc8_full.xml -q --tb=short
  ```
- **Result:** **`1897 passed, 2 deselected, 20 warnings in 1653.33s (0:27:33)`** (exit code `0`)
- **Comparison vs Pre-C8 Baseline:** `+12` passing offline tests (`1885` -> `1897`), `0` regressions, `0` failures.
- **Included New Phase `9R-C8` Suites:**
  - `tests/capabilities/test_phase9r_c8_capabilities.py` (5 tests: bootstrap registration/verifiers + shim identity + isolated terminal fail-closed verification + WhatsApp group risk / Spotify fail-closed verification + custom capability extension)
  - `tests/events/test_phase9r_c8_followups.py` (6 tests: EventBus bounded async queue + isolated memory shutdown preservation + ConversationSession post-lock turn discard + HTTP session pooling/close + scoped runtime callbacks + WhatsApp provenance strip/override)
  - `tests/architecture/test_architecture_rules.py` (`test_dependency_direction_phase9r_c8_boundaries` + C1–C7 architectural invariants)

---

## 2. Offline Runtime Probe (`scratch/run_probe_9rc8.py`)

- **Command:** `$env:TESTING='1'; .\agent\Scripts\python.exe scratch\run_probe_9rc8.py`
- **Output Artifact:** `scratch/probe_9rc8_results.json`
- **Summary:** **`passed=62/62 failed=0 PROD_DB_TOUCHES=0 LIVE_LLM_CALLS=0 EXTERNAL_APP_LAUNCHES=0`** (exit code `0`)
- **Coverage:** Scenarios `01–50` inherited from Phase `9R-C7` plus Scenarios `51–62` verifying `9R-C7` follow-ups (`51–54`), 29 canonical tools & 9 capabilities & verifiers (`55`), browser consolidation (`56`), WhatsApp group confirmation gate & cycle elimination (`57`), isolated terminal fail-closed verification (`58`), Spotify cycle break & fail-closed verifier (`59`), desktop/filesystem/VS Code/Antigravity/utilities (`60`), C8 shim class identity (`61`), and AST full-runtime `max_scc=48 <= 55` (`62`).

---

## 3. Frontend Test & Production Build Verification

- **Command:** `cd frontend; npm test -- --run; npm run build`
- **Vitest Result:** **`Test Files 9 passed (9)`**, **`Tests 55 passed (55)`** in `8.10s`
- **Production Build (`tsc && vite build`):** **`1621 modules transformed`**, **`✓ built in 6.19s`**, exit code `0`

---

## 4. Fresh-Process Importability & Reproducibility Checks

- **Fresh Imports (`TESTING=1`):** Verified `bootstrap.composition`, `bootstrap.capabilities`, `capabilities.registry`, `capabilities.browser.tools`, `capabilities.whatsapp.tools`, `capabilities.terminal.tools`, `capabilities.spotify.tools`, `capabilities.desktop.tools`, `capabilities.filesystem.tools`, `capabilities.vscode.tools`, `capabilities.antigravity.tools`, `capabilities.utilities.weather` -> `FRESH_IMPORTS_OK` (exit code `0`).
- **Resource Manager Reproducibility Parity:** Verified all 7 `.py` modules between `models/resource_manager/` and `providers/resource_manager/` satisfy `SEMANTIC_PARITY: True`.
