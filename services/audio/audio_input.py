"""
Audio Input implementation for Sam Voice Runtime.

Manages microphone capture lifecycle, audio frame buffering, RMS level monitoring,
and exclusive hardware locking. Decoupled from speech synthesis (TTS).
"""

import time
import math
import threading
from typing import Optional, Callable, Tuple, List
import numpy as np
from logs.logger import logger
from services.audio.audio_lock import acquire_microphone, audio_device_lock
from services.voice.runtime_state import AudioDeviceStatus

from services.audio.pyaudio_compat import pyaudio


class AudioInput:
    """
    Hardware microphone capture controller.
    """

    def __init__(self, sample_rate: int = 16000, chunk_size: int = 1024):
        self.sample_rate = sample_rate
        self.chunk_size = chunk_size
        self._pa: Optional[pyaudio.PyAudio] = None
        self._device_info: Optional[AudioDeviceStatus] = None
        self._stream = None
        self._is_active = False
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._capture_thread: Optional[threading.Thread] = None
        self._event_bus = None

    def _get_bus(self):
        if self._event_bus is None:
            try:
                from ui.events.event_bus import get_ui_event_bus
                self._event_bus = get_ui_event_bus()
            except Exception:
                pass
        return self._event_bus

    def initialize(self) -> AudioDeviceStatus:
        """Initializes PyAudio and resolves the microphone endpoint."""
        with self._lock:
            if self._pa is None:
                if pyaudio is None:
                    raise RuntimeError("PyAudio is not installed.")
                self._pa = pyaudio.PyAudio()

            dev_idx, name, host_api, default_rate, channels = self._resolve_input_device()
            self._device_info = AudioDeviceStatus(
                device_index=dev_idx,
                name=name,
                host_api=host_api,
                sample_rate=self.sample_rate,
                channels=channels,
                is_active=True,
                is_pinned=True,
            )
            logger.info(
                f"[AUDIO_INPUT][INIT] Resolved input device_index={dev_idx} "
                f"device_name=\"{name}\" host_api=\"{host_api}\" rate={self.sample_rate} channels={channels}"
            )
            return self._device_info

    def _resolve_input_device(self) -> Tuple[int, str, str, int, int]:
        """Resolves preferred microphone device (DirectSound or default)."""
        dev_count = self._pa.get_device_count()
        candidates = []
        for i in range(dev_count):
            try:
                info = self._pa.get_device_info_by_index(i)
                if info.get("maxInputChannels", 0) <= 0:
                    continue
                name = info.get("name", "")
                host_api_idx = info.get("hostApi", 0)
                api_name = self._pa.get_host_api_info_by_index(host_api_idx).get("name", "")
                is_directsound = "directsound" in api_name.lower()
                candidates.append((i, name, api_name, int(info.get("defaultSampleRate", 16000)), int(info.get("maxInputChannels", 1)), is_directsound))
            except Exception:
                continue

        # Prefer DirectSound input
        for c in candidates:
            if c[5]:
                return c[0], c[1], c[2], c[3], min(c[4], 2)

        # Fallback to default
        default_idx = self._pa.get_default_input_device_info()["index"]
        def_info = self._pa.get_device_info_by_index(default_idx)
        def_api = self._pa.get_host_api_info_by_index(def_info.get("hostApi", 0)).get("name", "")
        return default_idx, def_info.get("name", "Default Mic"), def_api, int(def_info.get("defaultSampleRate", 16000)), min(int(def_info.get("maxInputChannels", 1)), 2)

    def is_active(self) -> bool:
        with self._lock:
            return self._is_active

    def get_device_status(self) -> AudioDeviceStatus:
        if self._device_info is None:
            return self.initialize()
        return self._device_info

    def start(self, frame_callback: Optional[Callable[[np.ndarray, float], None]] = None) -> bool:
        """Starts streaming microphone capture via canonical AudioInputRuntime."""
        with self._lock:
            if self._is_active:
                return True
            self.initialize()
            self._stop_event.clear()
            self._is_active = True

        from services.audio.audio_input_runtime import get_audio_input_runtime
        air = get_audio_input_runtime()
        if not air.is_streaming():
            air.start()

        if frame_callback:
            air.add_consumer("AudioInput", frame_callback)

        bus = self._get_bus()
        if bus:
            bus.publish("LISTENING_STARTED", {"device": self._device_info.name if self._device_info else "Default"})
        return True

    def stop(self) -> None:
        """Stops microphone consumer subscription."""
        with self._lock:
            if not self._is_active:
                return
            self._is_active = False
            self._stop_event.set()

        from services.audio.audio_input_runtime import get_audio_input_runtime
        try:
            get_audio_input_runtime().remove_consumer("AudioInput")
        except Exception:
            pass

        bus = self._get_bus()
        if bus:
            bus.publish("LISTENING_STOPPED", {})
        logger.debug("[AUDIO_INPUT] Microphone consumer unsubscribed.")

    def shutdown(self) -> None:
        """Shuts down audio input and releases resources."""
        self.stop()
        with self._lock:
            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None
            self._device_info = None
