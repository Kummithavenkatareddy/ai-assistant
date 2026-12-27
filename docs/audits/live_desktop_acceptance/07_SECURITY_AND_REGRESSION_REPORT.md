# Live Desktop Acceptance — 07. Security and Regression Report

## 1. Security & Privacy Verification

- **Auth token handling:** `SAM_AUTH_TOKEN` is generated/read from environment only and passed to `main.py` via process `env` — **never** via CLI `--token` arguments, logs, or reports.
- **Authenticated compatibility check:** `probe_backend_health()` validates `GET /health` schema (`status=='ok'`, `execution_ready is True`, `version`) AND authenticated `GET /api/dock/state` with `Authorization: Bearer <token>`.
- **Local-only routing lock (Profile B):** `build_backend_env()` enforces `SAM_ALLOW_CLOUD_FALLBACK=0`, `SAM_ALLOW_CLOUD_INFERENCE=0`, `SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`, `SAM_VISUAL_ESCALATION_ENABLED=0`, verified live (`is_cloud_inference_allowed() == False`).
- **Honest microphone privacy defaults:** `SAM_AUTO_START_MIC=0` enforced; `AudioInputRuntime` starts with `listening=False` (`OFF` in `CLIENT_INGRESS` before client connects, `MUTED` in `BACKEND_MIC`).
- **No blind process killing:** `LauncherProcessLedger` terminates only `owned=True` subprocesses created by this launcher instance; external OVMS/backend/Chrome instances are preserved.
- **Production defaults untouched:** `config/settings.json` was not modified.

## 2. Clean Post-Fix Combined Backend Regression Suite (`AGENTS.md` §5)

Executed in ONE single clean run after the final source fix:

```powershell
python -m pytest tests/ui/ tests/safety/ tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py tests/perception/test_v2a_integrated_app.py tests/perception/test_v2_closure_postconditions.py -q --tb=short
```

Result: **`86 passed in 70.95s`** (0 failed, 0 skipped)

| Suite / File | Tests | Result |
|---|---:|---|
| `tests/architecture/test_architecture_rules.py` | 18 | PASS |
| `tests/perception/test_v2_closure_postconditions.py` | 2 | PASS |
| `tests/perception/test_v2a_integrated_app.py` | 4 | PASS |
| `tests/safety/test_safety_concurrency_and_execution_gates.py` | 10 | PASS |
| `tests/safety/test_safety_contracts_and_killswitch.py` | 7 | PASS |
| `tests/safety/test_windows_input_arbiter_and_security.py` | 6 | PASS |
| `tests/services/test_voice_session.py` | 16 | PASS |
| `tests/ui/test_floating_dock.py` | 5 | PASS |
| `tests/ui/test_permission_centre.py` | 4 | PASS |
| `tests/ui/test_v3b_annotations_and_lifecycle.py` | 4 | PASS |
| `tests/ui/test_v3c_launcher_tray_and_integration.py` | 6 | PASS |
| `tests/ui/test_launcher_readiness_hotfix.py` | 4 | PASS |
| **Total** | **86** | **86 passed** |

## 3. React Frontend Verification

| Check | Result | Timing |
|---|---|---|
| `BrowserInteractionCard.test.tsx` (Vitest v5.1.0) | **1 passed, 2 tests passed** | `3.47s` (`37ms` tests) |
| `tsc && vite build` (Vite v6.4.5) | **PASS** (1,623 modules transformed) | `5.68s` |

## 4. Historical Separation

- Historical `T5` full-suite (`1,944 passed`, `scratch/pytest_9f_final.xml`) and V2 Readiness `900.7s` co-residency runs were **not** re-run in this hotfix.
