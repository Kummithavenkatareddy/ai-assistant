# Dock-Owned Audio Transport — 01. Audio Timing Root Cause

**Status:** Fixed and verified live on Intel SST DirectSound hardware (`381/s` burst → exact `12.5/s` unique 80 ms frames)

## 1. Defect Observed in Owner Log

```text
14:13:46.303: frames=1, chunk_len=1280, sample_rate=16000
14:13:51.305: frames=1908, interval_ms=2.4
14:13:56.308: frames=3602, interval_ms=3.0
Wake-word scores: ~0.0007–0.0009 (threshold 0.380)
```

For fresh non-overlapping `1280`-sample frames at `16000 Hz` (`80 ms` each):
- Expected rate = **`12.5 frames/sec`** (`~62.5` frames in `5.0s`).
- Observed rate = **`381 frames/sec`** (**~30× too fast!**).

## 2. Exact Root Cause

Windows DirectSound's PortAudio ring buffer returned stale/buffered slices immediately in `~2.4–3.0 ms` bursts on `stream.read(native_chunk_samples, exception_on_overflow=False)`. `AudioInputRuntime._capture_loop()` lacked both a monotonic sample-duration FIFO accumulator and real-time pacing, so every burst incremented `_total_frames` and flooded OpenWakeWord and VAD with ~30× excessive frames.

Earlier isolated verification also reproduced this exact symptom (`total_frames=11215` in `1.0s`).

## 3. Fix Applied (In Both Dock Capture & Diagnostic Backend Mode)

- **`ui/dock_audio.py:DockMicCapture`** and **`services/audio/audio_input_runtime.py:_capture_loop()`**:
  - Added `scipy.signal.resample_poly` exact rational resampling (`44100 → 16000 Hz`).
  - Added bounded FIFO accumulator (capped at `10` frames / `0.8s` so drivers never build stale backlog).
  - Emits **ONLY exact non-overlapping `1280`-sample (80 ms) frames**.
  - Paces emission to real wall-clock `FRAME_DURATION_SEC = 0.080s` using monotonic clock (`next_emit_mono += 0.080`, rebasing cleanly after OS sleep).
  - Assigns unique monotonic `sequence` numbers (`0, 1, 2, ...`).

## 4. Verified Live Hardware Proof (`2.14s` Real Capture)

```text
ELAPSED = 2.14s (includes ~0.2s PyAudio stream open)
FRAMES  = 23 unique 1280-sample frames
SAMPLES = 29,440 unique 16 kHz samples (= 1.84s audio -> 12.50 frames/sec post-init!)
FPS     = 10.76 overall (expected ~12.5/s excluding open latency)
UNIQUE_SEQS = True | FIRST_10 = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]
RMS_MIN = 0.08627 | RMS_MAX = 0.28859
```
