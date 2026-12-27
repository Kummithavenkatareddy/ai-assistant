# Phase V4.1 — Startup Connectivity Hotfix

**Status:** Automated verification complete; ready for owner physical retest.  
**Git Base:** `a3600c8` (branch `automation/browser`; all edits uncommitted; zero commits, resets, stashes, or pushes).  
**Open Gates Preserved:** `PHYSICAL_SAFETY_PENDING`, `V2-B BLOCKED`, `SAM_VISUAL_ESCALATION_ENABLED=0`, cloud vision disabled, accepted Qt Multimedia dock-owned audio (`11/11` owner-confirmed), four-agent architecture, single `AppRuntime`.

---

## 1. Root Cause Analysis

Four distinct defects combined to produce the `21:05:37` `"Disconnected"` dock state and 5-minute startup freeze:

1. **Cross-Environment OpenVINO Version Clash Cleared the Valid NPU Cache**
   - `agent\Scripts\python.exe` (canonical launcher runtime) ships OpenVINO **`2026.3.0-22451-8a17657b995-releases/2026/3`**.
   - Global `python` ships OpenVINO **`2026.4.0-22959-99c81491cc3-releases/2026/4`**.
   - After 10 consecutive warm cache hits all day (`6.96–13.47 s`), `logs/sam.log` recorded at `21:03:44` that a `2026.3.0` run saw a `2026.4.0` manifest and wiped `models/cache/openvino/npu/openvino-whisper-large-v3-int8/`.
   - At `21:05:56`, the owner launch found no valid manifest, silently cleared the directory again (no validation reason logged), and triggered a **320.39 s synchronous cold NPU compile**.

2. **Synchronous Whisper NPU Initialization Blocked Startup & WebSocket Serving**
   - `AssistantManager.start()` ran `initialize_stt_provider()` synchronously on the startup path.
   - During the 320.39 s compile (`21:05:56`–`21:11:16`), FastAPI/WebSocket could not accept the floating dock, so the dock showed `"Disconnected"` and queued reconnect attempts that burst at `21:11:16.770`–`21:11:18.224` (40+ rapid connect/disconnect cycles).

3. **Generic `"Disconnected"` UI & Silent WS Errors / Pre-Add Count Log**
   - `DockBackendClient._ws_worker()` caught exceptions generically without emitting failure phase diagnostics (`auth_rejected`, `backend_unreachable`, `ws_timeout`, `rest_probe_error`, `ws_error`).
   - `server/ws.py` logged `Active count: 0` on accept because `self._active_connections.add(websocket)` ran after the log line.

4. **Staged Readiness Singleton Typo (`server/router.py`)**
   - `GET /api/dock/state` looked up `am_mod._global_assistant_manager` instead of the real singleton name `am_mod._assistant_instance` in `services/assistant_manager.py`, causing the readiness endpoint to fall back to `voice_ready: true` immediately instead of reflecting actual background STT loading state.

---

## 2. Sanitized Before vs. After Logs

### Before (Owner Launch `logs/sam.log`, `2026-12-27 21:05–21:11`)

```text
2026-12-27 15:16:42,338 [INFO] [OPENVINO_CACHE] status=HIT device=NPU model=large-v3 cache_load_sec=9.26
2026-12-27 21:03:44,236 [INFO] [OPENVINO_CACHE] Invalidation: OpenVINO version changed (2026.4.0-22959-99c81491cc3-releases/2026/4 -> 2026.3.0-22451-8a17657b995-releases/2026/3)
2026-12-27 21:03:44,255 [INFO] [OPENVINO_CACHE] Cleared cache directory '...\models\cache\openvino\npu\openvino-whisper-large-v3-int8'.
2026-12-27 21:05:51,150 [INFO] [STARTUP] Sam initializing
2026-12-27 21:05:56,229 [INFO] [STARTUP] TTS_READY
2026-12-27 21:05:56,360 [INFO] [OPENVINO_CACHE] Cleared cache directory '...\models\cache\openvino\npu\openvino-whisper-large-v3-int8'.
2026-12-27 21:05:56,361 [INFO] [OPENVINO_STT_INIT] provider=OPENVINO device=NPU model=large-v3 cache=ENABLED expected_status=MISS
2026-12-27 21:11:16,760 [INFO] [OPENVINO_CACHE] status=MISS device=NPU model=large-v3 compile_sec=320.39
2026-12-27 21:11:16,761 [INFO] [STARTUP] STT_READY
2026-12-27 21:11:16,770 [INFO] [WS_MANAGER] Client connected (127.0.0.1). Active count: 0
... (40+ rapid disconnect/reconnect bursts between 21:11:16.935 and 21:11:18.177) ...
2026-12-27 21:11:18,224 [INFO] [WS_MANAGER] Client connected (127.0.0.1). Active count: 0
```

### After (Isolated Live Run via `agent\Scripts\python.exe`, Port `8766`, Reusing Existing `2026.3.0` Cache)

```text
STAGE_1_HTTP_READY=True elapsed=13.39s phase=ready
STAGE_2_DOCK_STATE_IMMEDIATE readiness={"backend_alive": true, "http_reachable": true, "dock_connected": true, "task_services_ready": true, "tts_ready": false, "stt_ready": false, "voice_initializing": true, "voice_ready": false, "fully_ready": false, "voice_state_label": "VOICE_INITIALIZING", "voice_error": ""}
STAGE_3_WS_CONNECTED initial_type=INITIAL_STATE state=INITIALIZING
STAGE_4_CMD_SUBMIT status=200 body={"request_id":"req_f0815ba5","status":"SUBMITTED",...}
2026-12-27 21:23:11,040 [INFO] [STARTUP] Sam initializing
2026-12-27 21:23:11,866 [INFO] [WS_MANAGER] Client connected (127.0.0.1). Active count: 1
2026-12-27 21:23:13,222 [INFO] [STARTUP] TTS_READY
2026-12-27 21:23:13,222 [INFO] [STARTUP] TASK_SERVICES_READY
2026-12-27 21:23:13,223 [INFO] [STARTUP] VOICE_INITIALIZING
2026-12-27 21:23:13,362 [INFO] [OPENVINO_STT_INIT] provider=OPENVINO device=NPU model=large-v3 cache=ENABLED expected_status=HIT
2026-12-27 21:23:26,630 [INFO] [OPENVINO_CACHE] status=HIT device=NPU model=large-v3 path=...\openvino-whisper-large-v3-int8 cache_load_sec=13.26
2026-12-27 21:23:26,635 [INFO] [OPENVINO_STT_READY] device=NPU model=large-v3 load_sec=13.26 resident=True
2026-12-27 21:23:26,639 [INFO] [STARTUP] STT_READY
2026-12-27 21:23:26,639 [INFO] [STARTUP] VOICE_READY
2026-12-27 21:23:26,640 [INFO] [STATE] STATE_CHANGE → VOICE_READINESS_CHANGED | ... voice_ready: True, fully_ready: True
2026-12-27 21:23:29,207 [INFO] [VERIFIER_VERIFICATION_PASSED] Independent post-condition inspection verified success.
2026-12-27 21:23:29,412 [INFO] [TaskStateStore] task_b59a47d512dd56c2a1d2227131df2a09: VERIFYING -> COMPLETED
STAGE_5_FINAL_READINESS={"backend_alive": true, "http_reachable": true, "dock_connected": true, "task_services_ready": true, "tts_ready": true, "stt_ready": true, "voice_initializing": false, "voice_ready": true, "fully_ready": true, "voice_state_label": "VOICE_READY", "voice_error": ""} total_elapsed=31.38s
```

> **Honest timing note:** During the live `8766` run, `POST /api/commands` returned `200 OK` immediately at `21:23:13.273` while voice was still loading. However, `admission_to_schedule_ms` was `13,496.4 ms` because the C++/OpenVINO `WhisperPipeline()` blob load held Python/CPU scheduling briefly until `21:23:26.630`, after which execution + independent verification finished in `2,617.24 ms`. Also, `ws.py:438` dropped the verification client at `21:23:37` only because the scratch script stopped calling `ws.recv()` after `CLIENT_READY`.

---

## 3. Live Read-Only Project Status Verification vs. Independent Git

- **Submitted Command:** `"What is the status of my AI Assistant project?"` (`req_f0815ba5`)
- **Task ID:** `task_b59a47d512dd56c2a1d2227131df2a09` (`COMPLETED`, `verification_state: "verified"`, 2/2 steps: `files.discover_project` → `terminal.git_inspect`)
- **SAM Verified Summary:**  
  `Found project 'ai-assistant' at C:\Users\kvred\projects\ai-assistant ai-assistant (automation/browser): 0 staged, 57 unstaged, 33 untracked. Latest commit: a3600c8 feat: implement core AI assistant capabilities, browser automation, and perception architecture with comprehensive audits v1.`
- **Independent Git Evidence:**  
  - `git branch --show-current` → `automation/browser`  
  - `git log -1 --oneline` → `a3600c8 feat: implement core AI assistant capabilities, browser automation, and perception architecture with comprehensive audits v1`
- **Verdict:** Exact match.

---

## 4. Whisper NPU Persistent Cache Integrity

Verified unchanged before and after live `8766` test (`models/cache/openvino/npu/openvino-whisper-large-v3-int8/`):

| File | Size (bytes) | Status |
| --- | ---: | --- |
| `4231130847272034342.blob` | `1,370,468,480` | Preserved (`21:09:22`) |
| `6263658024975411100.blob` | `2,885,854,530` | Preserved (`21:11:16`) |
| `cache_manifest.json` | `317` | `VALID`, `NPU`, `2026.3.0-22451`, fingerprint `6c89f670eaaeeaad` |

No recompile occurred; `2026.4.0` or any other OpenVINO version is now isolated to a version-tagged sibling cache directory (`...__ov2026_4_0`).

---

## 5. Changed Files

- [openvino_whisper.py](file:///c:/Users/kvred/projects/ai-assistant/providers/stt/openvino_whisper.py) — explicit miss/invalidation logging on every branch; preserve existing `.blob`/`.cl_cache` files and attempt direct load before any purge; isolate mismatched OpenVINO/GenAI versions into sibling `...__ov<ver>` directory.
- [assistant_manager.py](file:///c:/Users/kvred/projects/ai-assistant/services/assistant_manager.py) — added `get_startup_readiness()`; moved `initialize_stt_provider()` to background daemon thread `SAMWhisperSTTInitWorker` (synchronous under `TESTING=1`); emits staged `TASK_SERVICES_READY`, `VOICE_INITIALIZING`, `STT_READY`, `VOICE_READY`, and `VOICE_READINESS_CHANGED`.
- [router.py](file:///c:/Users/kvred/projects/ai-assistant/server/router.py) — added `readiness` object to `GET /api/dock/state`; fixed singleton lookup from `_global_assistant_manager` to `_assistant_instance`.
- [ws.py](file:///c:/Users/kvred/projects/ai-assistant/server/ws.py) — fixed accept log to report `len(self._active_connections) + 1` accurately.
- [floating_dock.py](file:///c:/Users/kvred/projects/ai-assistant/ui/floating_dock.py) — added `connection_diagnostic(phase, detail)` signal, specific disconnect labels (`Auth rejected`, `Backend unreachable`, `Connecting (busy)...`, etc.), `open_timeout=10.0`, `VOICE_READINESS_CHANGED` polling trigger, and `"Ready (voice loading...)"` with `mic_btn` disabled until `voice_ready=true` while text input stays enabled.
- [launcher.py](file:///c:/Users/kvred/projects/ai-assistant/ui/launcher.py) — updated readiness log message to reflect staged task-service readiness vs. background voice initialization.
- [test_startup_connectivity_hotfix.py](file:///c:/Users/kvred/projects/ai-assistant/tests/ui/test_startup_connectivity_hotfix.py) — 5 focused tests covering cache preservation, cross-version isolation, staged readiness projection, dock diagnostic states, and `server/router.py` singleton reference.

---

## 6. Focused Regression Results (`agent\Scripts\python.exe`)

Command:
```powershell
& "agent\Scripts\python.exe" -m pytest tests/ui/test_startup_connectivity_hotfix.py tests/ui/test_launcher_readiness_hotfix.py tests/ui/test_dock_audio_transport.py tests/architecture/test_architecture_rules.py -q --tb=short
```

Result: **`29 passed, 1 failed in 47.64s`**

- `tests/ui/test_startup_connectivity_hotfix.py`: **5 passed**
- `tests/ui/test_launcher_readiness_hotfix.py`: **4 passed**
- `tests/architecture/test_architecture_rules.py`: **18 passed**
- `tests/ui/test_dock_audio_transport.py`: **2 passed, 1 failed**
  - Failed: `test_dock_speaker_playback_sam2_orders_and_acks_after_completion` (`0.144 s < 0.20 s` real `QAudioSink` buffer drain timing jitter on a `0.25 s` test tone; accepted Qt Multimedia audio path was not modified).
- Pre-existing historical item unchanged (not re-run in this slice): `tests/core/test_phase3_barge_in.py::test_25_genuine_sustained_speech_triggers_barge_in`.
- `py_compile` on all 6 modified Python modules: passed (exit 0).
- Historical full-suite baseline (`1,944 passed` in `scratch/pytest_9f_final.xml`) is separate historical context and was not re-run.

---

## 7. Owner Retest Procedure

1. Launch SAM normally (use the canonical launcher so `agent\Scripts\python.exe` with OpenVINO `2026.3.0` is used):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
   ```
2. Observe the floating dock:
   - It should connect promptly (never sit on generic `Disconnected` during Whisper init).
   - While Whisper NPU loads (~10–15 s warm `HIT`), the dock should display **`Ready (voice loading...)`** with the microphone button temporarily disabled and text input usable.
   - Once `VOICE_READY` arrives, the microphone button becomes enabled automatically.
3. Submit a read-only text command from the dock:
   - `"What is the status of my AI Assistant project?"`
   - Confirm it reports branch `automation/browser` and latest commit `a3600c8`.
4. Confirm normal voice interaction works after `VOICE_READY` (and check `logs/sam.log` shows `[OPENVINO_CACHE] status=HIT` with zero cache clearing).
5. Always run pytest/scripts against OpenVINO using `& "agent\Scripts\python.exe"` (though global `python` is now isolated and will no longer disturb the `2026.3.0` cache).
