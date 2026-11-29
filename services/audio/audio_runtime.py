"""
Audio Runtime master hardware manager for Sam.

This is the SINGLE component allowed to own audio hardware.
All audio output (speaker) and audio input (microphone) pass through here.
The UI and speech systems never interact directly with PortAudio.
"""

import math
import time
import threading
from typing import Optional, Dict, Any
import numpy as np
from logs.logger import logger
from services.audio.audio_output import AudioOutput
from interaction.voice.runtime_state import AudioDeviceStatus


class AudioRuntime:
    """
    Master Audio Runtime managing physical speaker output and microphone hardware.
    """

    def __init__(self):
        self._output = AudioOutput()
        self._lock = threading.RLock()
        self._is_initialized = False

    def initialize(self) -> None:
        """Initializes hardware endpoints."""
        with self._lock:
            if not self._is_initialized:
                logger.info("[AUDIO_RUNTIME] Initializing AudioRuntime hardware...")
                self._output.initialize()
                self._is_initialized = True
                logger.info("[AUDIO_RUNTIME] AudioRuntime initialized successfully.")

    def play(
        self,
        pcm: np.ndarray,
        sample_rate: int = 24000,
        channels: int = 2,
        request_id: str = "REQ-001",
        audio_test_id: Optional[str] = None,
        blocking: bool = False,
    ) -> bool:
        """Plays PCM audio through the physical speaker."""
        self.initialize()
        if audio_test_id:
            logger.debug(f"[AUDIO][{audio_test_id}][RUNTIME] AUDIO_TEST_ID={audio_test_id}")
        return self._output.play(
            pcm=pcm,
            sample_rate=sample_rate,
            channels=channels,
            request_id=request_id,
            audio_test_id=audio_test_id,
            blocking=blocking,
        )

    def stop_playback(self, request_id: Optional[str] = None) -> None:
        """Stops any active speaker playback immediately."""
        self._output.stop(request_id=request_id)

    def is_playing(self) -> bool:
        """Returns True if the speaker is currently outputting audio."""
        return self._output.is_playing()

    def get_speaker_status(self) -> AudioDeviceStatus:
        """Returns current status of the speaker output hardware."""
        self.initialize()
        return self._output.get_device_status()

    def test_speaker(self, duration: float = 1.0, freq: float = 523.25) -> bool:
        """
        Hardware speaker test.
        Generates a pure sine tone and plays it directly to the pinned Realtek speaker.
        NO AI, NO Kokoro, NO STT, NO wake engine, NO scheduler.
        """
        logger.info(f"[AUDIO_RUNTIME] TEST_SPEAKER initiated (freq={freq}Hz, duration={duration}s)...")
        self.initialize()

        sample_rate = 24000
        total_samples = int(sample_rate * duration)
        t = np.linspace(0, duration, total_samples, endpoint=False)
        # Generate clean sinusoidal wave with smooth attack/decay envelope to avoid clicks
        envelope = np.ones(total_samples, dtype=np.float32)
        fade_len = int(sample_rate * 0.05)
        if fade_len > 0:
            envelope[:fade_len] = np.linspace(0, 1, fade_len)
            envelope[-fade_len:] = np.linspace(1, 0, fade_len)

        tone = (np.sin(2 * np.pi * freq * t) * envelope * 0.75).astype(np.float32)

        result = self.play(
            pcm=tone,
            sample_rate=sample_rate,
            channels=2,
            request_id="DIAG-SPEAKER-TEST",
            blocking=True,
        )
        logger.info(f"[AUDIO_RUNTIME] TEST_SPEAKER finished (result={result}).")
        return result

    def shutdown(self) -> None:
        """Cleanly releases all audio hardware."""
        logger.info("[AUDIO_RUNTIME] Shutting down AudioRuntime...")
        with self._lock:
            self._output.shutdown()
            self._is_initialized = False
            logger.info("[AUDIO_RUNTIME] AudioRuntime shut down cleanly.")


_global_audio_runtime: Optional[AudioRuntime] = None
_runtime_lock = threading.Lock()


def get_audio_runtime() -> AudioRuntime:
    """Returns the singleton AudioRuntime instance."""
    global _global_audio_runtime
    if _global_audio_runtime is None:
        with _runtime_lock:
            if _global_audio_runtime is None:
                _global_audio_runtime = AudioRuntime()
    return _global_audio_runtime
