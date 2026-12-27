# Phase V3-A — Security & Regression Report

## 1. Security Invariants Verified
- **Authenticated single-backend access:** `/api/dock/preferences`, `/api/dock/state` protected by `Depends(verify_token)`. WebSocket `RESOLVE_BROWSER_INTERACTION` enforces `is_authenticated_ws` + `bound_session` match (`server/ws.py`).
- **Capture exclusion:** Live Win32 `GetWindowDisplayAffinity` verified **`ok=True`, `affinity=0x11` (`WDA_EXCLUDEFROMCAPTURE`)** (`hwnd=264758` in `summary_v3a.json`).
- **Passive focus safety:** Passive dock uses `Qt.WindowDoesNotAcceptFocus` + `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`; never steals focus from foreground apps during status updates.
- **No secret leakage:** `sanitize_dock_status_text()` masks passwords, OTPs, bearer tokens, API keys, and sensitive phrases (`"Protected interaction"`).
- **Duplicate submission prevention:** Client-side in-flight lock + server-side `ClientMessageDeduplicator` keyed by `client_message_id`.
- **No E-Stop bypass:** Dock never suppresses global double-Escape; ordinary resume never clears latched E-Stop; `Shift+Click` Stop / context menu routes to `/api/safety/emergency-stop`.
- **No raw visual coordinates / cloud vision:** `SAM_VISUAL_ESCALATION_ENABLED=0`, all cloud fallback flags `0`, production defaults preserved.
- **Contract purity:** `contracts/dock.py` is pure stdlib + typing (`test_dependency_direction_contracts_are_runtime_neutral` passed!).

## 2. Newly Executed Regression Tests (`AGENTS.md` §5)
Command:
```powershell
python -m pytest tests/ui/test_floating_dock.py tests/perception/ tests/execution/test_p1d2_overlay_and_auth.py tests/safety/ tests/providers/test_llm_gateway.py tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py -q --tb=short
```
- **Backend/UI suite:** **`116 passed, 1 skipped in 103.30s`** (**0 failures**).
- **React frontend production build (`frontend/`):** `tsc && vite build` — **built cleanly in `4.70s`** (0 errors, 1,623 modules).
- **Historical context (NOT re-run):** Full offline `T5` baseline (`1,944 passed` in `scratch/pytest_9f_final.xml`).

## 3. Physical Safety Status
- **`PHYSICAL_SAFETY_PENDING`** — zero physical mouse/keyboard evidence fabricated. Public third-party website autonomous trials (`V2-B`) remain **`BLOCKED`**.
