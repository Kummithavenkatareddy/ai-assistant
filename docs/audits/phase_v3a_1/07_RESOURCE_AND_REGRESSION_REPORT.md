# Phase V3-A.1 — Resource & Regression Report

## 1. Newly Executed Impact-Selected Regressions (`AGENTS.md` §5)
Command:
```powershell
python -m pytest tests/ui/ tests/safety/ tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py tests/perception/test_v2a_integrated_app.py tests/perception/test_v2_readiness.py -q --tb=short
```
- **Python backend + dock UI suite:** **`74 passed in 65.97s`** (0 failures, 0 skips).
- **React approval test (`frontend/`):** `BrowserInteractionCard.test.tsx` — **`2 passed`** (`4.17s`).
- **React frontend production build (`frontend/`):** `tsc && vite build` — **`built in 2.84s`** (0 errors, 1,623 modules).
- **Historical context (NOT re-run):** Full offline `T5` baseline (`1,944 passed` in `scratch/pytest_9f_final.xml`).

## 2. Resource & Win32 Capture Exclusion
- Inherited Phase V3-A PySide6 floating dock baseline: `91.7 ms` warm startup, `18.7 MB` incremental RSS, `0.0%` idle CPU.
- **Expanded Permission Centre live Win32 capture exclusion:** **`excl=True`, `affinity=0x11` (`WDA_EXCLUDEFROMCAPTURE`)** (`scratch/run_v3a1_acceptance.py`).

## 3. Production Safety Flags (Unchanged)
`SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=0`, `SAM_VISUAL_SCENE_OBSERVER_ENABLED=0`, `SAM_VISUAL_SCENE_SHADOW_MODE=1`, `SAM_BROWSER_EXECUTION_MODE=structured`, `SAM_VISUAL_ESCALATION_ENABLED=0`, cloud vision disabled.
