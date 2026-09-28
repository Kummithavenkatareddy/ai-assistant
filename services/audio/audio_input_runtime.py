"""
AudioInputRuntime: Single physical microphone owner for Sam.

Invariants:
- ONLY component that opens or owns the physical microphone.
- Captures continuous 16kHz mono PCM frames (80ms / 1280 samples).
- Thread-safe frame subscriber distribution.
- Holds acquire_microphone_lock("AudioInputRuntime") while running.
"""

from __future__ import annotations

import time
import math
import threading
from typing import Optional, Callable, Dict, Tuple
import numpy as np
import scipy.signal

from logs.logger import logger
from services.audio.audio_lock import acquire_microphone_lock, release_microphone_lock, get_current_microphone_owner
from services.audio.audio_utils import AudioDeviceManager, validate_audio_device

from services.audio.pyaudio_compat import pyaudio
from core.events import emit_event


class AudioInputRuntime:
    """
    Master microphone hardware controller and continuous audio frame producer.
    """

    SAMPLE_RATE = 16000
    CHANNELS = 1
    CHUNK_MS = 80
    CHUNK_SAMPLES = int(SAMPLE_RATE * CHUNK_MS / 1000)  # 1280 samples at 16kHz

    def __init__(self, sample_rate: int = 16000, chunk_ms: int = 80):
        self.sample_rate = sample_rate
        self.chunk_ms = chunk_ms
        self.chunk_samples = int(sample_rate * chunk_ms / 1000)

        self._pa: Optional[pyaudio.PyAudio] = None
        self._stream = None
        self._running = False
        self._lock = threading.RLock()
        self._capture_thread: Optional[threading.Thread] = None

        self._consumers: Dict[str, Callable[[np.ndarray, float], None]] = {}
        self._consumer_lock = threading.RLock()

        self._total_frames = 0
        self._native_rate = self.sample_rate
        self._native_channels = self.CHANNELS
        self._device_index: Optional[int] = None
        self._device_name: str = ""

    def add_consumer(self, consumer_id: str, callback: Callable[[np.ndarray, float], None]) -> None:
        """Registers a frame consumer callback: callback(frame_float32, rms)."""
        with self._consumer_lock:
            self._consumers[consumer_id] = callback
            logger.debug(f"[AudioInputRuntime] Registered frame consumer: '{consumer_id}'")

    def remove_consumer(self, consumer_id: str) -> None:
        """Removes a frame consumer callback."""
        with self._consumer_lock:
            if consumer_id in self._consumers:
                del self._consumers[consumer_id]
                logger.debug(f"[AudioInputRuntime] Removed frame consumer: '{consumer_id}'")

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running and self._stream is not None

    def is_streaming(self) -> bool:
        with self._lock:
            return self._running and self._stream is not None

    def start(self) -> bool:
        """
        Acquires physical microphone ownership, opens audio stream,
        and starts background capture loop.
        """
        with self._lock:
            if self._running:
                return True

            if pyaudio is None:
                logger.error("[AudioInputRuntime] PyAudio is not available.")
                return False

            # Acquire physical microphone lock
            cur_owner = get_current_microphone_owner()
            if cur_owner != "AudioInputRuntime":
                if not acquire_microphone_lock("AudioInputRuntime", timeout=5.0):
                    logger.warning("[AudioInputRuntime] Microphone lock busy; forcing release and acquiring...")
                    release_microphone_lock()
                    if not acquire_microphone_lock("AudioInputRuntime", timeout=2.0):
                        logger.error("[AudioInputRuntime] Failed to acquire physical microphone lock.")
                        return False

            self._pa = AudioDeviceManager.get_pyaudio()
            if self._pa is None:
                logger.error("[AudioInputRuntime] Failed to obtain PyAudio instance.")
                release_microphone_lock("AudioInputRuntime")
                return False

            try:
                device_meta = AudioDeviceManager.get_input_device(
                    caller="AudioInputRuntime",
                    purpose="audio_stream"
                )
                self._device_index = device_meta.device_index
                self._device_name = device_meta.name
                self._native_rate = device_meta.samplerate
                self._native_channels = device_meta.channels
            except Exception as exc:
                logger.warning(f"[AudioInputRuntime] Device resolution fallback: {exc}")
                self._device_index = None
                self._device_name = "Default Device"
                self._native_rate = self.sample_rate
                self._native_channels = self.CHANNELS

            stream = None
            for rate_try, ch_try in [
                (self._native_rate, self._native_channels),
                (48000, 2),
                (44100, 2),
                (self.SAMPLE_RATE, self.CHANNELS),
            ]:
                try:
                    frames_per_buf = int(self.chunk_samples * (rate_try / self.SAMPLE_RATE))
                    stream = self._pa.open(
                        rate=rate_try,
                        channels=ch_try,
                        format=pyaudio.paInt16,
                        input=True,
                        input_device_index=self._device_index,
                        frames_per_buffer=frames_per_buf,
                    )
                    self._native_rate = rate_try
                    self._native_channels = ch_try
                    break
                except Exception:
                    continue

            if stream is None:
                logger.error("[AudioInputRuntime] Failed to open microphone stream with resolved device.")
                release_microphone_lock("AudioInputRuntime")
                return False

            self._stream = stream
            self._running = True

            logger.info(
                f"[AUDIO] Microphone owner started\n"
                f"device_index={self._device_index} device_name=\"{self._device_name}\" "
                f"sample_rate={self._native_rate} channels={self._native_channels}"
            )
            logger.info("[AUDIO] AudioInputRuntime streaming")

            self._capture_thread = threading.Thread(
                target=self._capture_loop,
                daemon=True,
                name="AudioInputRuntimeCaptureThread"
            )
            self._capture_thread.start()

            try:
                from ui.events.event_bus import get_ui_event_bus
                from ui.events.events import EventType
                get_ui_event_bus().publish(EventType.MIC_LEVEL.value, {"rms": 0.0, "status": "ON"})
                emit_event("MIC_STATUS_CHANGED", {"status": "ON", "streaming": True})
            except Exception:
                pass

            return True

    def _capture_loop(self) -> None:
        """Continuous physical microphone capture and distribution loop."""
        native_chunk_samples = int(self.chunk_samples * (self._native_rate / self.SAMPLE_RATE))
        logger.debug("[AudioInputRuntime] Capture loop entered.")

        while self._running:
            try:
                raw_chunk = self._stream.read(native_chunk_samples, exception_on_overflow=False)
            except Exception as exc:
                if not self._running:
                    break
                logger.debug(f"[AudioInputRuntime] Stream read exception: {exc}")
                time.sleep(0.01)
                continue

            self._total_frames += 1

            # Convert to 16kHz mono int16 array in memory
            raw_int16 = np.frombuffer(raw_chunk, dtype=np.int16)
            if self._native_channels > 1 and len(raw_int16) % self._native_channels == 0:
                raw_int16 = raw_int16.reshape(-1, self._native_channels).mean(axis=1).astype(np.int16)

            if self._native_rate != self.SAMPLE_RATE:
                raw_float = raw_int16.astype(np.float32)
                num_target = int(len(raw_float) * self.SAMPLE_RATE / self._native_rate)
                resampled = scipy.signal.resample(raw_float, num_target)
                audio_int16 = np.clip(resampled, -32768, 32767).astype(np.int16)
            else:
                audio_int16 = raw_int16

            float_chunk = audio_int16.astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(float_chunk ** 2))) if len(float_chunk) > 0 else 0.0

            # Distribute frame to registered consumers
            with self._consumer_lock:
                consumers_snapshot = list(self._consumers.values())

            for consumer in consumers_snapshot:
                try:
                    consumer(float_chunk, rms)
                except Exception as consumer_exc:
                    logger.debug(f"[AudioInputRuntime] Consumer exception: {consumer_exc}")

        logger.debug("[AudioInputRuntime] Capture loop exited.")

    def stop(self) -> None:
        """Stops microphone capture and releases hardware resources."""
        with self._lock:
            if not self._running:
                return
            self._running = False

        # Wait for the background capture thread to exit its read loop BEFORE closing stream
        if self._capture_thread and self._capture_thread.is_alive():
            if threading.current_thread() != self._capture_thread:
                self._capture_thread.join(timeout=1.5)
            self._capture_thread = None

        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.stop_stream()
                except Exception:
                    pass
                try:
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None

            release_microphone_lock("AudioInputRuntime")
            logger.info("[AUDIO] AudioInputRuntime stopped")

            try:
                from ui.events.event_bus import get_ui_event_bus
                from ui.events.events import EventType
                get_ui_event_bus().publish(EventType.MIC_LEVEL.value, {"rms": 0.0, "status": "OFF"})
                emit_event("MIC_STATUS_CHANGED", {"status": "OFF", "streaming": False})
            except Exception:
                pass


_global_audio_input_runtime: Optional[AudioInputRuntime] = None
_air_lock = threading.Lock()


def get_audio_input_runtime() -> AudioInputRuntime:
    """Returns singleton AudioInputRuntime instance."""
    global _global_audio_input_runtime
    if _global_audio_input_runtime is None:
        with _air_lock:
            if _global_audio_input_runtime is None:
                _global_audio_input_runtime = AudioInputRuntime()
    return _global_audio_input_runtime
