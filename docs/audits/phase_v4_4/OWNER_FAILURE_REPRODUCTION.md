# Phase V4.4 — Owner Failure Reproduction & Root-Cause Evidence

**Date:** 2026-12-27  
**Base Commit:** `a3600c8` (branch `automation/browser`, uncommitted working tree preserved)  
**Real Local Model Runtime:** OVMS unified `Qwen3-VL-4B-Instruct` on Intel Arc GPU (`http://127.0.0.1:8101/v1`, PID `17236`, `load_s=2.69`, `rss_mb=3376.8`)  
**Python Environment:** `agent\Scripts\python.exe` (OpenVINO `2026.3.0`)

## 1. Owner V4.3 Baseline Verdict

Physical acceptance failed at **3/21 (14.3%)**:
- WhatsApp: `0/5`
- Spotify: `3/5` (preserved: open from closed, search & play `Naatu Naatu`, album track selection)
- Terminal: `0/2`
- Voice: `0/5`
- React Dashboard: `0/4`

## 2. First Failing Production Boundary per Owner Defect

| # | Area | Owner Symptom / Request | First Failing Boundary | Exact Root Cause Verified from Source & Live Logs | Fix Applied |
|---|------|-------------------------|------------------------|---------------------------------------------------|-------------|
| 1 | Voice / Wake Word | `"Hey SAM"` never triggered | `services/audio/audio_input_runtime.py` (`report_client_status`, `get_status`) & `server/ws.py:1190` | `WAKE_STANDBY` was sent by `ui/floating_dock.py:1330`, but `AudioInputRuntime.report_client_status()` only enabled `_listening_enabled` for `"LISTENING"`, silently dropping every wake-word PCM frame before `OpenWakeWord` saw it. `server/ws.py` also omitted `"WAKE_STANDBY"` from `AudioIngressGateway.set_muted()`. | Added `"WAKE_STANDBY"` handling to `report_client_status()`, `get_status()`, and `server/ws.py` (lines 1182, 1190). |
| 2 | Voice / Mute State | Mic mute unreliable (`streaming=True` stayed set) | `services/audio/audio_input_runtime.py:165,190,270,460` | `MIC_STATUS_CHANGED` and `get_status()` reported `streaming=bool(self._running)` even while `status="MUTED"` or denied/error. | Reported `streaming=bool(self._running and self._listening_enabled)` in `get_status()`, `set_listening()`, and `start()`, preserving `is_streaming()` compatibility. |
| 3 | Voice / Notifications | Spoken task-completion notifications silent | `interaction/voice/session.py:859,889` | Two compounding bugs: (a) `set_muted(True)` invalidated `_response_generation` and `_on_task_finished()` inherited that invalidated generation; (b) `should_announce` checked `bool(self._is_active or rec is not None)`, dropping notifications for typed-dock tasks and muted sessions where `_submitted_requests` had no entry. | Set `notify_gen = None` for independent terminal task notifications and allowed `is_known_session_task` (matching `session_id` or `_task_to_request`) to announce deduplicated `COMPLETED`/`FAILED`/`PARTIALLY_COMPLETED`/`OUTCOME_UNKNOWN`/`WAITING_FOR_USER` outcomes regardless of mute state. |
| 4 | Terminal / Discovery | `"search for my ai assistant folder lcoation"` Googled on browser.search | `orchestration/planning/planner.py:112` | Regex `l(?:o)?c?a?tion` did not match transposed typo `lcoation` AND passed wrong arg key `project_name` instead of `query` (`discover_project(query=...)`). | Updated regex to `l(?:oc|co)ation` and arg key to `query`. |
| 5 | Terminal / L1 Routing | `"What was my last commit?"` routed to `CHAT` | `agents/main_agent.py:247` | Malformed regex alternation required `"what is was my last commit"` and `"what is is currently playing"`. | Fixed `_LIVE_LOCAL_EVIDENCE_TASK_PATTERNS` in `agents/main_agent.py` and mirrored in `interaction/routing/layer1_router.py`. |
| 6 | Terminal / Perf | `terminal.git_inspect` timed out after 15–20s on large dirty repo | `capabilities/terminal/driver.py:290` & `tools.py:278` | `inspect_repository()` unconditionally ran `git diff --stat`, `git diff --cached --stat`, and `git remote -v` even for `query_kind="log"`/`"branch"`/`"status"`. | Scoped `diff --stat` to `query_kind in ("full", "diff")` (capped 8s) and `remote -v` to `query_kind in ("full", "remotes")`. Latency dropped from **>20s timeout** to **190.2–193.2 ms**. |
| 7 | Security Warning | `Unhandled action type 'files.discover_project', defaulting to DANGEROUS.` | `security/permission_manager.py:354` | Read-only V4 tools `files.discover_project` and `terminal.git_inspect` were absent from the SAFE allowlist. | Added both read-only tools to `SAFE` read-only policy list. |
| 8 | Spotify / Pause Hijack | `"pause spotify"` / `"pause it"` routed to `TASK_CONTROL(PAUSE)` | `agents/main_agent.py:599` | `_CONTROL_PAUSE_RESUME_PATTERNS` intercepted media controls when a non-media `WAITING_FOR_USER` task existed. | Excluded explicit media keywords and `"pause it"`/`"resume it"` without a `RUNNING` non-media task (or with recent media turn context). |
| 9 | Spotify / Current Track | `"what is currently playing"` routed to `CHAT` / fast-plan `None` | `agents/main_agent.py:247`, `layer1_router.py:513,570`, `planner.py:96` | Regex required `what'?s` or `what song/track is`, missing `what is currently playing`. | Added `what(?:'s|\s+is)\s+(?:currently\s+)?playing(?:\s+on\s+spotify)?`. |
| 10 | Planner Grounding | `PlannerAgent` received `capabilities=0` | `capabilities/registry.py:251`, `agents/planner_agent.py:281` | `CapabilityRegistry` lacked `list_capabilities()`, and after adding it both referenced `cap.app_id` instead of `ApplicationCapability.app_name` (`contracts/capability.py:50`). | Implemented `list_capabilities()` and switched both to `app_name` (yielding all **13** registered applications). |
| 11 | Scheduler Retry Cap | `spotify.play` retried once despite tool `max_retries=0` | `orchestration/scheduling/scheduler.py:1150` | Looked up `getattr(self, "tool_registry", None)`, whereas `DeterministicScheduler` stores `self.tool_calling_layer` (holding `.registry`/`.tool_registry`). | Resolved registry through `self.tool_calling_layer` so tool-level `max_retries=0` cap is enforced. |
| 12 | WhatsApp Rewrite | `TypeError: generate_chat() missing 1 required positional argument: 'prompt'` | `capabilities/whatsapp/message_formatter.py:246` | Passed `messages=[...]` instead of `prompt=...`, `system_instruction=...`, `policy=RoutingPolicy.CONVERSATIONAL`, `privacy_sensitive=True`, `allow_cloud_fallback=False`. | Fixed call signature; verified **7/7** against real local OVMS `Qwen3-VL-4B-Instruct` with zero cloud fallback. |
| 13 | WhatsApp Read | Active chat header mismatch (`"1 unread message <REDACTED_CONTACT>"`) | `capabilities/whatsapp/contact_resolver.py:269` | Only stripped trailing unread badges, leaving leading `"N unread message(s) "` prefix intact. | Added leading unread-badge regex stripping. |

## 3. Preserved Baseline & Safety Posture

- `PHYSICAL_SAFETY_PENDING` unchanged.
- `V2-B BLOCKED` unchanged.
- `SAM_VISUAL_ESCALATION_ENABLED=0` and cloud vision disabled.
- Four-agent architecture, single `AppRuntime`, accepted Qt Multimedia dock-owned audio, and OpenVINO `2026.3.0` Whisper NPU cache (`4.25 GB`, HIT in `11.83s`) preserved untouched.
- Spotify working paths (open from closed, search & play `Naatu Naatu`, album track selection) preserved untouched.
