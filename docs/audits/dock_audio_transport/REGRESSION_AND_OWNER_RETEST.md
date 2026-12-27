# Dock-Owned Audio Transport — 06. Regression and Owner Retest

## 1. Single Clean Combined Backend Regression Suite (`AGENTS.md` §5)

Executed in **ONE** clean run after all final source edits:

```powershell
python -m pytest tests/ui/ tests/safety/ tests/architecture/test_architecture_rules.py tests/services/test_voice_session.py tests/perception/test_v2a_integrated_app.py tests/perception/test_v2_closure_postconditions.py -q --tb=short
```

Result: **`97 passed in 71.60s`** (0 failed, 0 skipped — includes 3 new tests in `tests/ui/test_dock_audio_transport.py`: `SAM1` round-trip, `CLIENT_INGRESS` launcher default, and out-of-order `SAM2` `DockSpeakerPlayback` completion ACK!).

> Per prompt §15: regression counts alone do **not** establish an operational end-to-end voice assistant. Physical owner speech & audible playback remain separate mandatory owner checks below.

## 2. Exact Startup Command & Shortest Physical Retest

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

Keep the React dashboard **closed** initially:
1. Verify startup greeting plays through your **active Windows default output** (`Headphones (OnePlus Buds 4)` or Realtek speakers) with no `PLAYBACK_ACK_TIMEOUT` (now acknowledged by dock **only after real hardware playback ends**).
2. Click the floating dock **microphone icon** once:
   - Live waveform responds **directly** to your captured PCM audio (zero fake animation!).
   - Dock immediately enters **manual command listening** (`MANUAL_LISTEN_START` → `ConversationSession.activate()`) — **speak a command right away, no `"Hey Sam"` needed!**
3. Confirm Whisper transcribes, Qwen3-VL answers, and Kokoro plays cleanly through the dock's `DockSpeakerPlayback`!
4. Click the microphone icon again → capture stops & releases hardware cleanly.
5. Open React dashboard from tray → verify audio ownership stays on the dock and dashboard stays read-only.

## 3. Release Gates

- `SAM_VISUAL_ESCALATION_ENABLED=0`, cloud vision disabled.
- **`PHYSICAL_SAFETY_PENDING`**, physical owner speech, and physical audibility remain pending owner execution.
- **`V2-B` public website autonomous testing remains `BLOCKED`**.
