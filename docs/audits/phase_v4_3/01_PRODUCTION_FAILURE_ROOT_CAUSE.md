# Phase V4.3 — Production Failure Root Cause

**Status:** Core production root causes identified and fixed; automated verification **`129 passed, 1 pre-existing synthetic-tone VAD failure (test_25)`** via `agent\Scripts\python.exe`. Live OVMS-backed owner retest pending (OVMS `8101` stopped during this turn).  
**Git Base:** `a3600c8` (branch `automation/browser`; all changes uncommitted; zero commits/resets/stashes/pushes).  
**Source Log Audited:** `logs/sam.log.1` (`2026-12-27 22:22:52–22:34:56`) and `logs/sam.log` (`22:34:57–22:35:23`).

---

## Summary of Exact Verified Root Causes

1. **SAM1 `seq=0,1,0,1` & 48% Audio Loss (`ui/dock_audio.py`, `ui/floating_dock.py`) — HUGE LIVE DISCOVERY:**
   - Opening `QAudioSource` on Windows 11 triggered spurious `QMediaDevices.audioOutputsChanged` and `audioInputsChanged` signals for the **exact same** device IDs every ~320 ms.
   - `DockAudioDeviceManager` blindly emitted `devices_changed`, and `FloatingDockWindow._on_audio_devices_changed()` called `switch_device_if_active()` → `self.start(sid)` → destroyed `QAudioSource`, wiped `_fifo`, **reset `self._sequence = 0`**, and dropped ~140 ms every ~280 ms.
   - Reproduced live (`SEQS: [0, 1, 0, 1, 0, 1, 0, 1, 2, 0, 1, 0, 1]`, `13 frames / 2s`).
   - **Impact:** Destroyed `OpenWakeWord` contiguous 16-frame windowing and fed choppy audio to Whisper (`"Start something."`, `"Thank you."` hallucinations).

2. **WhatsApp `hess late` → `Hess late.` (`req_136dfe3b`, `capabilities/whatsapp/message_formatter.py:257`):**
   - Exact log line at `22:30:22,171`:
     `cannot import name 'get_llm_gateway' from 'providers.llm.gateway'; using deterministic fallback.`
   - `providers/llm/gateway.py` is a functional module exposing `generate_chat(...)`, not `get_llm_gateway()`. The caught `ImportError` silently fell back to punctuation-only formatting.

3. **Spotify `play naatu naatu` (`req_82244934` / `req_749b024f`):**
   - `SpotifyPlayTool._do_execute()` fabricated a fake `selected_result` (`result_type=TRACK`) without searching Spotify first, causing `SpotifyController.play_track()` to scan 29 Home Screen buttons (`Play Daily Mix 1/2/3`) and fail with `SPOTIFY_TRACK_PLAYBACK_FAILED`.
   - `orchestration/task_graph/task.py:49` defaulted step `retry_policy` to `max_retries=1`, overriding `SpotifyPlayTool`'s `max_retries=0`, so `DeterministicScheduler` retried the identical failing step.
   - `OutcomeEvaluationService` formatted `PARTIALLY_COMPLETED` summaries solely from `completed_steps` (`"Launched/Focused spotify"`), hiding the failed playback step.

4. **Misleading `"On it: Open Something."` for `WAITING_FOR_USER` (`interaction/voice/session.py:599`):**
   - `notify_task_admitted()` skipped the admission ack only for `("REJECTED", "FAILED", "CANCELLED")` — not `WAITING_FOR_USER`, `CLARIFICATION_REQUIRED`, or `WAITING_APPROVAL`.

5. **Manual Mic Click Emitted `WAKE_WORD_DETECTED` (`interaction/voice/session.py:1061`):**
   - `activate(skip_spoken_ack=True)` unconditionally emitted `WAKE_WORD_DETECTED` (`wake_word='hey_sam'`) even for explicit manual clicks.

6. **React Dashboard WebSocket Auth Race & Client Role (`frontend/src/hooks/useWebSocket.ts`, `server/ws.py`):**
   - `useWebSocket()` called `webSocketService.connect()` immediately on mount **before** `ensureApiReady()` finished exchanging `#bootstrap=<code>`, opening `/ws` with `token=null` and triggering a `4001` `AUTH_FAILED` close.
   - Dashboard tabs were not distinguished from the floating dock in `server/ws.py`, so `has_active_clients()` treated dashboard tabs as audio-egress targets.

7. **Planner Empty Pruned Catalogue (`agents/planner_agent.py`):**
   - If `select_relevant_tools(goal)` returned `[]`, `PlannerAgent.plan()` did not expand back to `expand_tool_catalogue()` and did not log effective `(tools=..., capabilities=...)` counts.
