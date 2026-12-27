# Phase V4.4 — Acceptance Gate Handover

**Date:** 2026-12-27  
**Base Commit:** `a3600c8` (branch `automation/browser`; all changes remain uncommitted — zero commits, resets, stashes, or pushes)  
**Status:** **READY FOR CONCISE OWNER PHYSICAL VERIFICATION** (automated & live local model/backend/transport gates verified; physical room mic/speaker & UI clicks remain owner-gated)

## 1. Gate-by-Gate Summary

| Gate | Automated / Live Local Evidence | Status | Owner Physical Check Needed? |
|------|----------------------------------|--------|------------------------------|
| **Gate 1: Voice** | `WAKE_STANDBY` frame delivery fixed (`1/1` vs `0`); `MUTED` reports `streaming=False` (`0` leak); 60s sustained `SAM1` (`750` frames, `960,000/960,000` samples, `0` drops, `79.3–81.2 ms`); real `OpenWakeWord` (`hey_sam.onnx`) silence `0.0007–0.0008`, Kokoro `"Hey Sam"` **`score=0.963`, `confirmed=1`**; real Whisper Large-v3 NPU cache **HIT (`11.83s`)** (`What is the status of my AI assistant project?`, `Pause Spotify.`); real Kokoro spoken notifications while `MUTED` & typed (`458,752` B & `358,400` B, dedup `0`). | **PASS (live transport & models)** | Yes — brief real-room `"Hey SAM"` wake + mute + hear completion notification. |
| **Gate 2: Terminal** | `POST /api/commands` `"search for my ai assistant folder lcoation"` → `COMPLETED` (`files.discover_project`, `532.3 ms`, no Google search); `"What was my last commit?"` routed to `ACTIONABLE_TASK` → `terminal.git_inspect(query_kind='log')`; `inspect_repository` optimized from **>20s timeout** to **190.2–193.2 ms** matching independent Git (`automation/browser`, `a3600c8`); read-only allowlist warning eliminated. | **PASS** | Optional spot-check via dock. |
| **Gate 3: Spotify** | Working open/Naatu Naatu/album selection preserved; `"pause spotify"`, `"pause it"` (even with `WAITING_FOR_USER` task), `"resume spotify"`, `"what is currently playing"` route cleanly to `spotify.shortcut`; unsupported equalizer query not forced to fake shortcut; `spotify_running=true` confirmed; scheduler now enforces tool `max_retries=0`. | **PASS (routing & contracts)** | Yes — confirm audible `PLAYING -> PAUSED -> PLAYING` on real Spotify. |
| **Gate 4: WhatsApp** | Real local OVMS `Qwen3-VL-4B-Instruct` (`allow_cloud_fallback=False`, `fallback=None`): **6/7 exact/clean, 1/7 ambiguous typo (`hess late` → `Hess is late.`)**, Telugu preserved, Telugu-English handled (`179.6–1150.4 ms`); leading `"1 unread message "` prefix stripped; `prepare_for_authorization()` fails closed (`UNKNOWN_CONTACT`, `sent=False`). | **PASS (live OVMS & fail-closed auth)** | Yes — optional self-chat send/read/contextual-reply check (no third-party sends run automatically). |
| **Gate 5: Dashboard** | `POST /api/auth/bootstrap-issue` + `bootstrap-exchange` `200/200`; `/api/tasks`, `/api/agents`, `/api/system/telemetry`, `/api/settings` `200`; `has_active_audio_clients()` `False` (dashboard only) / `True` (with dock); **`88` live WS events** streamed during real Terminal task; reconnect `True`; `frontend` `tsc && vite build` `2.67s`. | **PASS (live backend/WS/build)** | Yes — open Dashboard from tray and confirm visual views. |
| **Gate 6: Regression & Deliverables** | Impacted backend pytest: **`184 passed`**, `1 pre-existing synthetic-tone failure` (`test_25`, VAD thresholds untouched); `frontend` build **PASS**; all 8 files written under `docs/audits/phase_v4_4/`. | **PASS** | Review & sign off. |

## 2. Modified Production Files (Uncommitted on `a3600c8`)

- `services/audio/audio_input_runtime.py` — `WAKE_STANDBY` support in `report_client_status()`, `get_status()`, `start()`; accurate `streaming=False` when `MUTED` or denied/error.
- `server/ws.py` — Added `"WAKE_STANDBY"` to `AudioIngressGateway.set_muted()` sync.
- `interaction/voice/session.py` — Independent `notify_gen=None` and `is_known_session_task` check so muted/typed-dock tasks speak deduplicated completion notifications.
- `agents/main_agent.py` — Fixed broken `_LIVE_LOCAL_EVIDENCE_TASK_PATTERNS` regexes for `"last commit"` and `"currently playing"`; protected `"pause spotify"`/`"pause it"` from hijacking non-media `WAITING_FOR_USER` tasks.
- `interaction/routing/layer1_router.py` — Mirrored `"currently playing"` live-evidence patterns.
- `orchestration/planning/planner.py` — Added `what is currently playing` shortcut; fixed typo `lcoation` and wrong arg key (`project_name` → `query`) on `files.discover_project`.
- `capabilities/registry.py` — Added `list_capabilities()` using `ApplicationCapability.app_name`.
- `agents/planner_agent.py` — Fixed `build_capability_catalogue()` to read `cap.app_name` and dict keys from `cap.actions`.
- `orchestration/scheduling/scheduler.py` — Resolved tool registry through `self.tool_calling_layer` so tool-level `max_retries=0` cap is enforced.
- `capabilities/terminal/driver.py` & `capabilities/terminal/tools.py` — Passed `query_kind` into `inspect_repository()` so `log`/`branch`/`status` skip expensive `git diff --stat` and `remote -v` (`>20s` → `~190 ms`).
- `security/permission_manager.py` — Added read-only `files.discover_project` and `terminal.git_inspect` to SAFE allowlist.
- `capabilities/whatsapp/message_formatter.py` — Fixed `generate_chat()` signature (`prompt`, `system_instruction`, `privacy_sensitive=True`, `allow_cloud_fallback=False`).
- `capabilities/whatsapp/contact_resolver.py` — Stripped leading `"N unread message(s) "` badge prefix.
- Updated contract tests: `tests/capabilities/test_v4_3_closure.py`, `tests/server/test_audio_ingress.py`, `tests/services/test_frontend_audio_architecture.py`, `tests/services/test_phase10r_wake_remediation.py`.

## 3. Shortest Owner Retest Procedure (Single Launch)

Launch SAM normally:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

Verify 5 quick real-world items:
1. Enable **Hands-Free Wake Standby (Hey SAM)** from the dock menu → say **"Hey SAM, what is the status of my AI Assistant project?"** (confirms wake word + STT + spoken completion).
2. Click the dock **Mute** icon → type **"What was my last commit?"** (confirms mute stays off AND you still hear the spoken completion notification).
3. Type **"Pause Spotify"**, then **"Resume Spotify"**, then **"What is currently playing?"**.
4. Open **Dashboard** from the tray icon → confirm Overview/Agents/Tasks/System/Settings populate live.
5. *(Optional)* In your own WhatsApp self-chat, verify `"i wont comming today"` rewrites cleanly before send and unread badge doesn't break contact matching.

## 4. Safety & Governance Flags Preserved

- `PHYSICAL_SAFETY_PENDING`
- `V2-B BLOCKED`
- `SAM_VISUAL_ESCALATION_ENABLED=0`
- Cloud vision disabled
- OpenVINO `2026.3.0` persistent Whisper NPU cache (`4.25 GB`) untouched
- Owned OVMS daemon (`task-2266`, PID `17236`) stopped cleanly after verification.
