# Phase V2 Readiness — Final Regression & Configuration Report

## 1. Production Defaults & Rollback Configuration (`config/settings.py`)
All production defaults remain unchanged and disabled by default:

| Environment Variable | Default | Purpose |
|---|---|---|
| `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED` | `0` (`False`) | Gates `_run_adaptive_observation_step()` & `verify_milestone_goal_aware()` inside `BrowserTaskManager` |
| `SAM_VISUAL_SCENE_OBSERVER_ENABLED` | `0` (`False`) | Gates read-only `VisualSceneObserver` |
| `SAM_VISUAL_SCENE_SHADOW_MODE` | `1` (`True`) | Keeps scene observer strictly read-only |
| `SAM_BROWSER_EXECUTION_MODE` | `structured` | Default execution routing mode |
| `SAM_VISUAL_ESCALATION_ENABLED` | `0` (`False`) | Raw visual coordinate grounding remains disabled |
| `SAM_ALLOW_CLOUD_FALLBACK` / `SAM_ALLOW_CLOUD_INFERENCE` / `SAM_PERCEPTION_ALLOW_CLOUD_VISION` | `0` | Cloud vision strictly disabled during local pilot |

**Rollback:** Leaving `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=0` and `SAM_VISUAL_SCENE_OBSERVER_ENABLED=0` immediately restores baseline structured execution with zero loss of existing safety controls (`SafetyController`, `WindowsInputArbiter`, `BrowserActionValidator`, `AuthoritativeAriaSnapshotRegistry`).

## 2. Newly Executed Focused Offline Regression Suite (`AGENTS.md` §5)
Command executed after all V2 readiness source fixes (`task_manager.py`, `verification.py`, `dynamic_ui_tracker.py`, `browser_lifecycle.py`, `scene_observer.py`, `scene_shadow.py`, `server/router.py`, `server/ws.py`):

```powershell
python -m pytest tests/perception/ tests/execution/test_p1d2_overlay_and_auth.py tests/execution/test_p1d_grounding_hardening.py tests/execution/test_p1c_visual_grounding.py tests/safety/ tests/providers/test_llm_gateway.py tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py -k "not real_window" -q --tb=short
```

**Newly executed result:** **`159 passed, 1 skipped in 75.67s`** (zero failures).
Includes:
- `tests/perception/test_v2_readiness.py` (structural challenge corroboration, backend dismiss guards, real `execute_task_loop()` adaptive path & telemetry, revoked `PerceptionService` consent never restored by `resume_after_human()`).
- `tests/perception/test_v12_adaptive_and_handoff.py` & `test_visual_scene_observer.py`.
- P1-D2 overlay/auth, P1-D grounding hardening, P1-C visual grounding.
- Safety controller & emergency-stop invariants (`tests/safety/`).
- Provider local-only routing (`tests/providers/test_llm_gateway.py`).
- Architecture boundary purity (`tests/architecture/test_architecture_rules.py` — `perception/` zero forbidden imports, zero `aria_snapshot` leaks).
- Voice lifecycle & cancellation (`tests/services/test_voice_session.py`).

**Frontend note:** `frontend/src/components/approvals/BrowserInteractionCard.tsx` was not modified after Phase V1.2 (previously verified: `BrowserInteractionCard.test.tsx` `2 passed` + `npm run build` `5.85s`).
**Historical context (NOT re-run here):** Full offline `T5` baseline (`1,944 passed` in `scratch/pytest_9f_final.xml`) is retained strictly as historical context per `AGENTS.md` §5; no full `T5` run was claimed or executed in this phase.

## 3. Source Files Modified / Added (Working Tree on Base Commit `a3600c8`)
- **Modified:**
  - `capabilities/browser/drivers/browser_lifecycle.py`
  - `capabilities/browser/dynamic_ui_tracker.py`
  - `capabilities/browser/task_manager.py`
  - `capabilities/browser/verification.py`
  - `config/settings.py`
  - `contracts/perception.py`
  - `frontend/src/components/approvals/BrowserInteractionCard.tsx`
  - `perception/__init__.py`
  - `server/router.py`
  - `server/ws.py`
- **Added:**
  - `capabilities/browser/obstruction_detector.py`
  - `capabilities/browser/scene_shadow.py`
  - `perception/scene_observer.py`
  - `tests/perception/test_visual_scene_observer.py`
  - `tests/perception/test_v12_adaptive_and_handoff.py`
  - `tests/perception/test_v2_readiness.py`
  - `docs/audits/phase_v1/`, `docs/audits/phase_v1_1/`, `docs/audits/phase_v1_2/`, `docs/audits/phase_v2_readiness/`
- **Ignored reproducible runner:** `scratch/run_v2_readiness_suite.py`

No Git commits, resets, stashes, or destructive operations were performed. Historical V1/V1.1/V1.2 files were preserved untouched.

## 4. Reproducible Live Command
```powershell
$rt = "C:\Users\kvred\projects\sam-model-runtime\scripts"
try {
    & "$rt\start-model.ps1" -Role unified -Port 8101 -WaitReadySec 90
    python scratch/run_v2_readiness_suite.py --sustained-sec 900
} finally {
    & "$rt\stop-model.ps1" -Role unified
    & "$rt\status.ps1" -Json
}
```
OVMS stopped cleanly after every run (`services: {}`, `system_available_ram_mb=18,650.4 MB` after final Part B verification; `+5,840.4 MB` freed on shutdown after the 15-minute full-stack run).
