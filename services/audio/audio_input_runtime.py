"""
AudioInputRuntime: Single physical microphone owner for Sam.

Invariants:
- ONLY component that opens or owns the physical microphone.
- Captures continuous 16kHz mono PCM frames (80ms / 1280 samples).
- Thread-safe frame subscriber distribution.
- Holds acquire_microphone_lock("AudioInputRuntime") while running.
"""

from __future__ import annotations

import os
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
from events.state import emit_event


def resolve_effective_audio_mode(explicit_mode: Optional[str] = None) -> str:
    """Single authoritative resolver for audio ownership mode ('BACKEND_MIC' | 'CLIENT_INGRESS')."""
    raw = str(explicit_mode or os.getenv("SAM_AUDIO_MODE") or "").strip().upper()
    if raw in ("STANDALONE_HARDWARE", "BACKEND_MIC", "HARDWARE", "PYAUDIO"):
        return "BACKEND_MIC"
    if raw in ("CLIENT_INGRESS", "FRONTEND", "BROWSER", "WEB"):
        return "CLIENT_INGRESS"
    return "CLIENT_INGRESS"


class AudioInputRuntime:
    """
    Master microphone hardware controller and continuous audio frame producer.
    """

    SAMPLE_RATE = 16000
    CHANNELS = 1
    CHUNK_MS = 80
    CHUNK_SAMPLES = int(SAMPLE_RATE * CHUNK_MS / 1000)  # 1280 samples at 16kHz

    def __init__(self, sample_rate: int = 16000, chunk_ms: int = 80, mode: Optional[str] = None):
        self.sample_rate = sample_rate
        self.chunk_ms = chunk_ms
        self.chunk_samples = int(sample_rate * chunk_ms / 1000)
        self.mode = resolve_effective_audio_mode(mode)

        self._pa: Optional[pyaudio.PyAudio] = None
        self._stream = None
        self._running = False
        self._lock = threading.RLock()
        self._capture_thread: Optional[threading.Thread] = None

        self._consumers: Dict[str, Callable[[np.ndarray, float], None]] = {}
        self._consumer_lock = threading.RLock()

        self._total_frames = 0
        self._last_level_emit: float = 0.0
        self._native_rate = self.sample_rate
        self._native_channels = self.CHANNELS
        self._device_index: Optional[int] = None
        self._device_name: str = "Frontend Microphone (Client Ingress)"
        # Privacy-safe default: NEVER record/listen until explicit authorization or SAM_AUTO_START_MIC=1
        _auto_mic = os.getenv("SAM_AUTO_START_MIC", "0").strip().lower() in ("1", "true", "yes")
        self._listening_enabled: bool = _auto_mic
        self._client_mic_status: str = "IDLE"  # IDLE | READY | LISTENING | MUTED | STOPPED | PERMISSION_REQUIRED | PERMISSION_DENIED | DEVICE_LOST | ERROR
        self._client_mic_error: Optional[str] = None
        self._active_ingress_session_id: Optional[str] = None
        self._client_track_meta: Dict[str, Any] = {}
        self._last_signal_stats: Dict[str, Any] = {}
        self._last_frame_at: float = 0.0
        self._silent_frames_streak: int = 0
        self._zero_signal_warning: bool = False
        self._last_output_log_mono: float = 0.0

    @staticmethod
    def _normalize_mode(mode: Optional[str]) -> str:
        raw = str(mode or "CLIENT_INGRESS").strip().upper()
        if raw in ("STANDALONE_HARDWARE", "BACKEND_MIC", "HARDWARE", "PYAUDIO"):
            return "BACKEND_MIC"
        return "CLIENT_INGRESS"

    def set_operating_mode(self, mode: str) -> str:
        """Explicitly switches between exclusive CLIENT_INGRESS and BACKEND_MIC modes."""
        norm = self._normalize_mode(mode)
        with self._lock:
            if norm != self.mode and self._running:
                self.stop()
            self.mode = norm
            if norm == "CLIENT_INGRESS":
                self._device_name = "Frontend Microphone (Client Ingress)"
            return self.mode

    def record_ingress_signal(self, stats: Dict[str, Any]) -> None:
        """Records bounded privacy-safe signal telemetry from ingress decoding."""
        if isinstance(stats, dict) and stats:
            with self._lock:
                self._last_signal_stats = dict(stats)

    def report_client_status(
        self,
        *,
        status: str,
        device_name: Optional[str] = None,
        error: Optional[str] = None,
        session_id: Optional[str] = None,
        track_meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Synchronizes authoritative physical capture status reported by frontend AudioInputManager."""
        norm_status = str(status or "READY").strip().upper()
        with self._lock:
            self._client_mic_status = norm_status
            self._client_mic_error = error
            if device_name:
                self._device_name = device_name
            if session_id is not None:
                self._active_ingress_session_id = session_id or None
            if isinstance(track_meta, dict):
                self._client_track_meta = dict(track_meta)

            if norm_status in ("PERMISSION_REQUIRED", "PERMISSION_DENIED", "STOPPED", "DEVICE_LOST", "DEVICE_UNAVAILABLE", "ERROR"):
                self._listening_enabled = False
            elif norm_status == "MUTED":
                self._listening_enabled = False
            elif norm_status in ("LISTENING", "WAKE_STANDBY"):
                self._listening_enabled = True
                if not self._running and self.mode == "CLIENT_INGRESS":
                    self._running = True

            snapshot = self.get_status()
        try:
            emit_event("MIC_STATUS_CHANGED", {
                "status": snapshot["status"],
                "listening": snapshot["listening"],
                "streaming": snapshot["streaming"],
                "device_name": snapshot["device_name"],
                "error": snapshot["error"],
                "mode": snapshot["mode"],
            })
        except Exception:
            pass
        return snapshot

    def get_status(self) -> Dict[str, Any]:
        """Returns authoritative microphone capture, permission, and mode telemetry."""
        with self._lock:
            if self.mode == "CLIENT_INGRESS" and self._client_mic_status in (
                "PERMISSION_REQUIRED",
                "PERMISSION_DENIED",
                "STOPPED",
                "DEVICE_LOST",
                "DEVICE_UNAVAILABLE",
                "ERROR",
            ):
                return {
                    "status": self._client_mic_status,
                    "listening": False,
                    "streaming": False,
                    "mode": self.mode,
                    "device_name": self._device_name,
                    "error": self._client_mic_error,
                    "total_frames": self._total_frames,
                    "track_meta": dict(self._client_track_meta),
                    "signal": dict(self._last_signal_stats),
                }
            frames_arriving = bool(self._last_frame_at > 0.0 and (time.time() - self._last_frame_at) < 2.0)
            client_connected = bool(
                self._active_ingress_session_id
                or self._client_mic_status in ("LISTENING", "WAKE_STANDBY", "MUTED")
                or frames_arriving
            )
            if self.mode == "CLIENT_INGRESS" and not client_connected:
                return {
                    "status": "OFF" if self._client_mic_status in ("IDLE", "READY", "STOPPED") else self._client_mic_status,
                    "listening": False,
                    "streaming": False,
                    "capture_active": False,
                    "frames_arriving": False,
                    "mode": self.mode,
                    "device_name": self._device_name,
                    "error": self._client_mic_error,
                    "total_frames": self._total_frames,
                    "track_meta": dict(self._client_track_meta),
                    "signal": dict(self._last_signal_stats),
                }
            if self.mode == "CLIENT_INGRESS" and self._client_mic_status == "WAKE_STANDBY" and self._listening_enabled:
                effective_status = "WAKE_STANDBY"
            elif self.is_listening:
                effective_status = "ON"
            elif self._client_mic_status == "MUTED" or (self.is_streaming() and not self._listening_enabled):
                effective_status = "MUTED"
            else:
                effective_status = "OFF"
            return {
                "status": effective_status,
                "listening": bool(self.is_listening and effective_status != "WAKE_STANDBY"),
                "streaming": bool(self._running and self._listening_enabled),
                "capture_active": bool(self._running and (self._stream is not None or frames_arriving)),
                "frames_arriving": frames_arriving,
                "zero_signal_warning": bool(self._zero_signal_warning),
                "mode": self.mode,
                "device_name": self._device_name,
                "error": self._client_mic_error,
                "total_frames": self._total_frames,
                "track_meta": dict(self._client_track_meta),
                "signal": dict(self._last_signal_stats),
            }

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
            if self.mode == "CLIENT_INGRESS":
                return self._running
            return self._running and self._stream is not None

    def is_streaming(self) -> bool:
        with self._lock:
            if self.mode == "CLIENT_INGRESS":
                return self._running
            return self._running and self._stream is not None

    @property
    def is_listening(self) -> bool:
        with self._lock:
            if self.mode == "CLIENT_INGRESS":
                return self._running and self._listening_enabled
            return self._running and self._stream is not None and self._listening_enabled

    def set_listening(self, enabled: bool) -> bool:
        """
        Enables or disables microphone listening (mute/unmute) without tearing down PyAudio stream.
        When listening is disabled, stream capture continues to prevent buffer overflow,
        but audio frames are not distributed to speech/wakeword consumers.
        """
        with self._lock:
            if not self._running:
                if enabled:
                    started = self.start()
                    self._listening_enabled = started
                    status_str = "ON" if started else "OFF"
                    try:
                        emit_event("MIC_STATUS_CHANGED", {
                            "status": status_str,
                            "listening": self._listening_enabled,
                            "streaming": self._running,
                            "device_name": self._device_name,
                        })
                    except Exception:
                        pass
                    return started
                return False

            self._listening_enabled = bool(enabled)
            status_str = "ON" if self._listening_enabled else "MUTED"
            logger.info(f"[AUDIO] AudioInputRuntime listening state set to: {status_str} (enabled={self._listening_enabled})")

            try:
                emit_event("MIC_STATUS_CHANGED", {
                    "status": status_str,
                    "listening": self._listening_enabled,
                    "streaming": bool(self._running and self._listening_enabled),
                    "device_name": self._device_name,
                })
                if not self._listening_enabled:
                    emit_event("AUDIO_LEVEL", {
                        "source": "MIC",
                        "level": 0.0,
                        "rms": 0.0,
                        "is_speech": False,
                        "muted": True,
                        "timestamp": time.time(),
                    })
            except Exception:
                pass
            return True

    def toggle_listening(self) -> bool:
        """Toggles listening state between ON and MUTED."""
        with self._lock:
            return self.set_listening(not self.is_listening)

    def feed_client_frame(self, frame_float32: np.ndarray, rms: float, session_id: Optional[str] = None) -> None:
        """
        Feeds an audio frame supplied by a client Ingress Gateway to registered consumers.
        Frame must be 16kHz mono Float32 numpy array (typically 1280 samples / 80ms).
        """
        if not self._running:
            return

        self._total_frames += 1
        self._last_frame_at = time.time()

        if not self._listening_enabled:
            return

        # Emit throttled real microphone level for UI voice orb visualization (20Hz)
        now = time.monotonic()
        if now - self._last_level_emit >= 0.05:
            self._last_level_emit = now
            try:
                from events.state import get_vad_active
                is_speech = bool(rms > 0.025 or get_vad_active())
                norm_level = min(1.0, float(rms * 4.5))
                emit_event("AUDIO_LEVEL", {
                    "source": "MIC",
                    "level": round(norm_level, 3),
                    "rms": round(rms, 4),
                    "is_speech": is_speech,
                    "timestamp": time.time(),
                })
            except Exception:
                pass

        # Distribute frame to registered consumers (e.g. ConversationSession, SamWakeWordEngine)
        with self._consumer_lock:
            consumers_snapshot = list(self._consumers.values())

        for consumer in consumers_snapshot:
            try:
                consumer(frame_float32, rms)
            except Exception as consumer_exc:
                logger.debug(f"[AudioInputRuntime] Consumer exception: {consumer_exc}")

    def start(self, mode: Optional[str] = None) -> bool:
        """
        Starts audio capture runtime in an explicitly exclusive mode:
        - CLIENT_INGRESS: receives client audio frames without opening backend PyAudio.
        - BACKEND_MIC: acquires exclusive physical microphone lock and opens PyAudio stream.
        """
        with self._lock:
            target_mode = resolve_effective_audio_mode(mode or self.mode)
            if self._running:
                if target_mode == self.mode:
                    return True
                logger.info(f"[AUDIO] Switching running AudioInputRuntime mode {self.mode} -> {target_mode}")
                self.stop()
            self.mode = target_mode
            if self.mode == "BACKEND_MIC" and "Client Ingress" in str(self._device_name):
                self._device_name = "Backend Microphone (Pending Resolve)"

            # In CLIENT_INGRESS mode (unless _pa is explicitly injected by hardware unit tests),
            # the frontend owns physical microphone hardware exclusively.
            # Privacy-safe startup: NEVER claim listening=True or streaming=True before a client
            # actually connects and reports authorized LISTENING state.
            if self.mode == "CLIENT_INGRESS" and self._pa is None:
                self._running = True
                if self._client_mic_status not in ("LISTENING", "WAKE_STANDBY"):
                    self._listening_enabled = False
                self._device_name = "Frontend Microphone (Client Ingress)"
                logger.info("[AUDIO] AudioInputRuntime started in exclusive CLIENT_INGRESS mode (awaiting authorized client stream; no backend PyAudio stream).")
                try:
                    snap = self.get_status()
                    emit_event("MIC_STATUS_CHANGED", {
                        "status": snap["status"],
                        "listening": snap["listening"],
                        "streaming": snap["streaming"],
                        "frames_arriving": snap.get("frames_arriving", False),
                        "device_name": self._device_name,
                        "mode": self.mode,
                    })
                except Exception:
                    pass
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
                emit_event("MIC_LEVEL", {"rms": 0.0, "status": "ON" if self._listening_enabled else "MUTED"})
                emit_event("MIC_STATUS_CHANGED", {
                    "status": "ON" if self._listening_enabled else "MUTED",
                    "listening": self._listening_enabled,
                    "streaming": bool(self._listening_enabled),
                    "device_name": self._device_name,
                })
            except Exception:
                pass

            return True

    def _capture_loop(self) -> None:
        """Continuous physical microphone capture paced accurately to real wall-clock sample duration.

        Fixes DirectSound ring-buffer catch-up bursts (~381 chunks/sec -> exact ~12.5 unique 80ms frames/sec).
        """
        from math import gcd
        from scipy.signal import resample_poly

        frame_dur_sec = float(self.chunk_samples) / float(self.SAMPLE_RATE)
        native_chunk_samples = max(256, int(round(self._native_rate * frame_dur_sec)))
        g = gcd(self.SAMPLE_RATE, int(self._native_rate))
        up, down = self.SAMPLE_RATE // g, int(self._native_rate) // g
        fifo = np.empty(0, dtype=np.int16)
        next_emit_mono = time.monotonic() + frame_dur_sec
        logger.debug("[AudioInputRuntime] Capture loop entered (paced 80ms FIFO).")

        while self._running:
            try:
                raw_chunk = self._stream.read(native_chunk_samples, exception_on_overflow=False)
            except Exception as exc:
                if not self._running:
                    break
                logger.debug(f"[AudioInputRuntime] Stream read exception: {exc}")
                time.sleep(0.01)
                continue

            if not raw_chunk:
                time.sleep(0.005)
                continue

            raw_int16 = np.frombuffer(raw_chunk, dtype=np.int16)
            if self._native_channels > 1 and len(raw_int16) % self._native_channels == 0:
                mono_f = raw_int16.reshape(-1, self._native_channels).astype(np.float32).mean(axis=1)
            else:
                mono_f = raw_int16.astype(np.float32)

            if self._native_rate != self.SAMPLE_RATE and mono_f.size > 0:
                resampled = resample_poly(mono_f, up, down)
                chunk_16k = np.clip(np.rint(resampled), -32768, 32767).astype(np.int16)
            else:
                chunk_16k = np.clip(np.rint(mono_f), -32768, 32767).astype(np.int16)

            if chunk_16k.size == 0:
                continue

            fifo = np.concatenate((fifo, chunk_16k))
            if fifo.size > self.chunk_samples * 10:
                fifo = fifo[-(self.chunk_samples * 2):]

            while fifo.size >= self.chunk_samples and self._running:
                sleep_s = next_emit_mono - time.monotonic()
                if sleep_s > 0.002:
                    time.sleep(min(sleep_s, 0.08))
                if time.monotonic() - next_emit_mono > 0.5:
                    next_emit_mono = time.monotonic()
                audio_int16 = fifo[:self.chunk_samples].copy()
                fifo = fifo[self.chunk_samples:]
                next_emit_mono += frame_dur_sec

                self._total_frames += 1
                self._last_frame_at = time.time()

                float_chunk = audio_int16.astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(float_chunk ** 2))) if len(float_chunk) > 0 else 0.0
                peak = float(np.max(np.abs(float_chunk))) if len(float_chunk) > 0 else 0.0
                nz = float(np.mean(np.abs(float_chunk) > 1e-6)) if len(float_chunk) > 0 else 0.0
                if self._listening_enabled:
                    if peak < 0.0005:
                        self._silent_frames_streak += 1
                        if self._silent_frames_streak >= 30:  # ~2.4s of dead/near-zero input
                            self._zero_signal_warning = True
                    else:
                        self._silent_frames_streak = 0
                        self._zero_signal_warning = False
                    self._last_signal_stats = {
                        "rms": round(rms, 6),
                        "peak": round(peak, 6),
                        "nonzero_ratio": round(nz, 4),
                        "zero_signal_warning": bool(self._zero_signal_warning),
                    }

                if not self._listening_enabled:
                    now = time.monotonic()
                    if now - self._last_level_emit >= 0.5:
                        self._last_level_emit = now
                        try:
                            emit_event("AUDIO_LEVEL", {
                                "source": "MIC",
                                "level": 0.0,
                                "rms": 0.0,
                                "is_speech": False,
                                "muted": True,
                                "timestamp": time.time(),
                            })
                        except Exception:
                            pass
                    continue

                now = time.monotonic()
                if now - self._last_level_emit >= 0.05:
                    self._last_level_emit = now
                    try:
                        from events.state import get_vad_active
                        is_speech = bool(rms > 0.025 or get_vad_active())
                        norm_level = min(1.0, float(rms * 4.5))
                        emit_event("AUDIO_LEVEL", {
                            "source": "MIC",
                            "level": round(norm_level, 3),
                            "rms": round(rms, 4),
                            "is_speech": is_speech,
                            "timestamp": time.time(),
                        })
                    except Exception:
                        pass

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
                try:
                    release_microphone_lock("AudioInputRuntime")
                except Exception:
                    pass

            logger.info("[AUDIO] AudioInputRuntime stopped")

            try:
                emit_event("MIC_LEVEL", {"rms": 0.0, "status": "OFF"})
                emit_event("MIC_STATUS_CHANGED", {
                    "status": "OFF",
                    "listening": False,
                    "streaming": False,
                    "device_name": self._device_name,
                })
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


def reset_audio_input_runtime() -> None:
    """Stops and resets singleton AudioInputRuntime cleanly."""
    global _global_audio_input_runtime
    with _air_lock:
        inst = _global_audio_input_runtime
        _global_audio_input_runtime = None
    if inst is not None:
        try:
            inst.stop()
        except Exception:
            pass
