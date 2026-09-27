"""
Audio Controller for Sam Desktop UI.

Coordinates audio hardware diagnostics (TEST SPEAKER, TEST VOICE, STOP AUDIO)
and manages push-to-talk interactions via AudioRuntime and TTSRuntime.
"""

import threading
from typing import Optional
from logs.logger import logger
from services.audio.audio_runtime import get_audio_runtime
from pipelines.voice.tts_runtime import get_tts_runtime
from pipelines.voice.speech_input_runtime import get_speech_input_runtime
from services.audio.audio_input_runtime import get_audio_input_runtime
from services.voice.runtime_state import AudioDeviceStatus


class AudioController:
    """
    Controller connecting UI buttons to production voice_runtime components.
    """

    def __init__(self):
        self._audio_runtime = get_audio_runtime()
        self._tts_runtime = get_tts_runtime()
        self._speech_input = get_speech_input_runtime()
        self._input_runtime = get_audio_input_runtime()

    def is_mic_active(self) -> bool:
        """Returns True if the physical microphone runtime is currently streaming."""
        return self._input_runtime.is_streaming()

    def toggle_microphone(self) -> bool:
        """
        Toggles physical microphone streaming state through AudioInputRuntime.
        Returns the new active streaming state (True if ON, False if OFF).
        """
        if self._input_runtime.is_streaming():
            self._input_runtime.stop()
            logger.info("[AudioController] Microphone toggled OFF via AudioInputRuntime.")
            return False
        else:
            success = self._input_runtime.start()
            logger.info(f"[AudioController] Microphone toggled ON via AudioInputRuntime (success={success}).")
            return self._input_runtime.is_streaming()

    def test_speaker(self) -> None:
        """Plays test tone on background thread to prevent blocking Qt event loop."""
        logger.info("[UI][AUDIO_TEST]\ntest=SPEAKER\nsource=SamMainWindow")
        threading.Thread(
            target=self._audio_runtime.test_speaker,
            name="TestSpeakerWorker",
            daemon=True,
        ).start()

    def test_voice(self, text: str = "Hello. This is Sam.") -> None:
        """Speaks test sentence on background thread."""
        logger.info("[UI][AUDIO_TEST]\ntest=VOICE\nsource=SamMainWindow")
        threading.Thread(
            target=self._tts_runtime.test_voice,
            args=(text,),
            name="TestVoiceWorker",
            daemon=True,
        ).start()

    def stop_all_audio(self) -> None:
        """Stops active speech and playback immediately."""
        self._tts_runtime.stop()
        self._audio_runtime.stop_playback()

    def start_push_to_talk(self) -> None:
        """Starts mic capture on a background thread to prevent Qt UI thread freezing."""
        from config.settings import get_voice_pipeline
        if get_voice_pipeline() == "CLOUD":
            logger.info("[PushToTalk] Cloud voice pipeline is active and continuously streaming.")
            return

        threading.Thread(
            target=self._speech_input.start_push_to_talk,
            name="PTTStartWorker",
            daemon=True,
        ).start()

    def stop_push_to_talk(self) -> None:
        """Stops mic capture on a background thread."""
        from config.settings import get_voice_pipeline
        if get_voice_pipeline() == "CLOUD":
            return

        threading.Thread(
            target=self._speech_input.stop_push_to_talk,
            name="PTTStopWorker",
            daemon=True,
        ).start()

    def get_speaker_status(self) -> AudioDeviceStatus:
        return self._audio_runtime.get_speaker_status()

    def is_speaking(self) -> bool:
        return self._tts_runtime.is_speaking()
