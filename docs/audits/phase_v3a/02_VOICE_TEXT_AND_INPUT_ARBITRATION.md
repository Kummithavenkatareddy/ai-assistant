# Phase V3-A — Voice, Text Input & Focus Arbitration

## 1. Shared Voice Runtime (Zero Duplication)
- The dock **never** opens a second microphone stream or loads a second Whisper/Kokoro instance.
- Microphone button sends `TOGGLE_MIC` over the existing authenticated `/ws` connection.
- `GET /api/dock/state` reads live `AudioInputRuntime` (`status`, `listening`, `signal.rms`) and `ConversationSession.state`.
- **Honest listening indicator:** `_WaveformWidget` animates **exclusively** when `mic_capturing=True` and `state == LISTENING` (or `SPEAKING`); when mic is `DENIED`, `UNAVAILABLE`, `ERROR`, or `MUTED`, the button disables/mutes and the waveform stays completely flat (verified in `test_floating_dock_widget_ui_draft_waveform_and_capture_exclusion`).
- Whisper Large-v3 NPU, Kokoro CPU, wake-word detection, and TTS barge-in remain owned exclusively by the backend voice runtime.

## 2. Expandable Text Input Behavior
- Deliberate click on keyboard button expands the compact multiline `_CommandTextEdit` panel below the pill and focuses it (`activateWindow()` + `setFocus()`).
- **`Enter`:** submits command (`SUBMIT_COMMAND` with `client_message_id` and `metadata.source="FLOATING_DOCK"`).
- **`Shift+Enter`:** inserts newline.
- **`Escape`:** collapses the input panel (does **not** intercept or suppress global double-Escape emergency stop).
- **Empty submissions:** rejected locally before network send.
- **Duplicate submissions:** blocked both client-side (`_in_flight_cmd_id` + disabled `Send` button until `COMMAND_ACCEPTED`) and server-side (`ClientMessageDeduplicator` in `server/ws.py`).
- **Draft preservation:** closing the panel preserves unsent draft text until successfully acknowledged.
- **All commands enter canonical `UnifiedInputPipeline`** — dock never calls browser execution methods directly.

## 3. Passive Focus & Input Arbitration
- **Passive state:** `Qt.WindowDoesNotAcceptFocus` + Win32 `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` so passive status updates never steal foreground focus from Chrome or other apps.
- **Active text entry:** swaps `WS_EX_NOACTIVATE` off ONLY while the text input panel is open, then restores `WS_EX_NOACTIVATE` immediately on collapse/submit.
- **Safety preserved:** dock interactions are **not** globally exempted from physical user takeover or `SafetyController`; `Shift+Click` on Stop or `Right-click → Emergency Stop` posts to `/api/safety/emergency-stop`.
- **Sanitization:** `sanitize_dock_status_text()` strips passwords, OTPs, bearer tokens, API keys, and sensitive phrases (`"Protected interaction"`), keeping messages concise (`<= 84 chars`).
