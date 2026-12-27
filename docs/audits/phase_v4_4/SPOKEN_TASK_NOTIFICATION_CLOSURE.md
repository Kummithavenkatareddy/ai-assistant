# Phase V4.4 — Spoken Task-Completion Notification Closure

**Date:** 2026-12-27  
**Modified Module:** `interaction/voice/session.py` (`_on_task_finished`, lines 857–898)

## 1. Root Cause of Silent Notifications (Two Compounding Defects)

1. **Invalidated `response_generation` inheritance:** Calling `ConversationSession.set_muted(True)` increments `self._response_generation` and calls `TTSRuntime.invalidate_generation(session_id, self._response_generation)`. Previously, `_on_task_finished()` passed that invalidated generation into `speak()`, causing `TTSRuntime.speak()` (`tts.py:557`) to silently drop every `NOTIFY-task_...` utterance while muted.
2. **Typed-dock / inactive-session gating:** `should_announce` required `bool(self._is_active or rec is not None)`. Because `notify_task_admitted()` only records into `self._task_to_request` (not `self._submitted_requests`), any typed-dock command or task completing while the voice session was `MUTED` or not `_is_active` had `rec=None`, silently dropping the spoken notification.

## 2. Minimal Surgical Fix

- In `interaction/voice/session.py`:
  - Set `notify_gen = None` for independent terminal task notifications so microphone mute invalidation never drops speaker output.
  - Added `is_known_session_task = bool(rec is not None or (task_id_str and task_id_str in self._task_to_request) or (ev_sess and ev_sess == self.session_id))` so deduplicated terminal outcomes (`COMPLETED`, `PARTIALLY_COMPLETED`, `FAILED`, `OUTCOME_UNKNOWN`, `WAITING_FOR_USER`) announce independently of `TEXT` vs `VOICE` input or mic mute state.
  - Kept `ev_sess != self.session_id` cross-session isolation and `dedup_key` duplicate suppression intact.

## 3. Live Real-Kokoro Verification (`task-2429`)

Executed with real `kokoro-v1.0.onnx` (`af_heart`, initialized in `1.15s`), `ConversationSession.state == MUTED`, `gen_invalidated=1`, `_is_active=False`, and **no** prior `notify_task_admitted()` call (simulating a typed-dock task finishing while muted):

| Scenario | Spoken Phrase Logged | Audio Format & Signal | Egress Delivered | Deduplicated |
|----------|---------------------|-----------------------|------------------|--------------|
| Typed-dock `TASK_COMPLETED` while `MUTED` | `'Branch automation/browser at commit a3600c8.'` | `24000 Hz`, `2 ch`, `float32`, `114,688` samples (`458,752` bytes), `RMS=0.0745`, `NZ=1.0` | **Yes (`chunks=1`)** | N/A |
| Typed-dock `TASK_FAILED` while `MUTED` | `"I couldn't complete read WhatsApp messages: Contact not found"` | `24000 Hz`, `2 ch`, `float32`, `89,600` samples (`358,400` bytes), `RMS=0.0753`, `NZ=1.0` | **Yes (`chunks=1`)** | N/A |
| Duplicate `TASK_FAILED` event | *(suppressed)* | N/A | **`chunks=0`** | **Yes** |

*Note:* `PLAYBACK_ACK_TIMEOUT` after `8.78s` is expected in the headless probe because the test egress lambda did not emit a client ACK packet back to `TTSRuntime`. End-to-end physical speaker audibility of the notification remains a quick 1-step owner check.
