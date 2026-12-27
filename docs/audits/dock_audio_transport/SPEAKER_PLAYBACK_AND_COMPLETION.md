# Dock-Owned Audio Transport — 04. Speaker Playback and Completion

## 1. `DockSpeakerPlayback` Architecture (`ui/dock_audio.py`)

- Consumes existing `TTS_AUDIO_START` / binary `SAM2` / `TTS_AUDIO_END` / `TTS_AUDIO_CANCEL` events.
- Buffers chunks per `request_id` and sorts strictly by `chunkIndex` (out-of-order resilient).
- Re-resolves active Windows default physical output device **at playback time** (supports `Headphones (OnePlus Buds 4)` ↔ `Realtek Speaker` switches automatically; virtual cables excluded).
- Plays via `AudioOutput.play(..., blocking=True)` on dedicated background thread (`DockSpeakerPlaybackThread`), never blocking the Qt UI thread.
- Sends **`PLAYBACK_COMPLETED` ONLY after actual hardware playback ends**, `PLAYBACK_INTERRUPTED` on cancel/barge-in, and handles failures cleanly without hanging in `SPEAKING`.

## 2. Verified Out-of-Order `SAM2` Test (`test_dock_speaker_playback_sam2_orders_and_acks_after_completion`)

- Sent `chunk_index=1` **before** `chunk_index=0` for a `0.25s` 440 Hz tone at `24 kHz`.
- Verified `START` fired before `COMPLETE`, and elapsed time between `START` and `COMPLETE` was `>= 0.20s` (real hardware playback completion, NOT enqueue ACK!).

## 3. Honest Boundary

Physical audibility of startup greeting and Kokoro speech through your active headphones/speakers remains **PENDING physical owner confirmation**.
