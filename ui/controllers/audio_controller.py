"""
Audio Controller for Sam Desktop UI.

Coordinates audio hardware diagnostics (TEST SPEAKER, TEST VOICE, STOP AUDIO)
and manages push-to-talk interactions via AudioRuntime and TTSRuntime.
"""

import threading
from typing import Optional
from logs.logger import logger
from voice_runtime.audio_runtime import get_audio_runtime
from voice_runtime.tts_runtime import get_tts_runtime
from voice_runtime.speech_input_runtime import get_speech_input_runtime
from voice_runtime.runtime_state import AudioDeviceStatus


class AudioController:
    """
    Controller connecting UI buttons to production voice_runtime components.
    """

    def __init__(self):
        self._audio_runtime = get_audio_runtime()
        self._tts_runtime = get_tts_runtime()
        self._speech_input = get_speech_input_runtime()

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
