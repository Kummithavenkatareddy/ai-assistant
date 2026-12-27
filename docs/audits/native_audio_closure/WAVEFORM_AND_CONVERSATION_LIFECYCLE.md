# Native Audio Closure — 04. Waveform and Conversation Lifecycle

## 1. Fake Waveform Sine-Wave Removed (`ui/floating_dock.py:_WaveformWidget`)

Previously, whenever `active=True` and `rms <= 0.005`, `_WaveformWidget.paintEvent()` rendered a fake bouncing sine wave:
```python
amp = 0.28 + 0.14 * math.sin(self._phase + i * 0.9)
```
Combined with PyAudio DirectSound looping stale `0.24..0.31` buffers, the bars moved continuously even in a dead-quiet room!

**Fix:** Removed the fake sine-wave fallback completely. Bars now render strictly from **real fresh PCM amplitude** (`if self._active and self._rms > 0.001:`), staying calm/flat in a quiet room and responding smoothly to real speech.

## 2. Manual Activation Spoken Ack Race Eliminated (`interaction/voice/session.py`)

Previously, clicking the dock microphone triggered an `"I'm here"` spoken ack **before** returning to command listening, feeding echo back into the microphone and triggering false barge-in cancellations during `PROCESSING`.

**Fix:** Added `skip_spoken_ack: bool = False` to `ConversationSession.activate()`. `MANUAL_LISTEN_START` in `server/ws.py` calls `cs.activate(async_ack=False, skip_spoken_ack=True)` → **immediate silent transition to `ACTIVE_LISTENING`** (zero spoken echo, zero delayed capture, zero false barge-in!). Genuine user barge-in safeguards remain completely intact.
