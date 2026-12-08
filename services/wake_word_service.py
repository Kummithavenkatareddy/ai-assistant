import time
from typing import Optional
from logs.logger import logger
from services.wakeword.engine import SamWakeWordEngine

class WakeWordService:
    def __init__(self) -> None:
        self.detector: Optional[SamWakeWordEngine] = None
        self._last_detection_timestamp: float = 0.0

    @property
    def last_detection_timestamp(self) -> float:
        if self.detector and hasattr(self.detector, "last_detection_timestamp"):
            return self.detector.last_detection_timestamp
        return self._last_detection_timestamp

    @last_detection_timestamp.setter
    def last_detection_timestamp(self, value: float) -> None:
        self._last_detection_timestamp = value
        if self.detector and hasattr(self.detector, "last_detection_timestamp"):
            self.detector.last_detection_timestamp = value

    def start(self, audio_device=None, *, require_physical_device: bool = False) -> bool:
        try:
            from services.audio.audio_utils import AudioDeviceManager, AudioInputDevice
            if audio_device is None:
                if require_physical_device:
                    audio_device = AudioDeviceManager.get_input_device(caller="WakeWordService.start", purpose="wake_detection")
                else:
                    try:
                        from services.audio.audio_input_runtime import get_audio_input_runtime
                        air_mode = get_audio_input_runtime().mode
                    except Exception:
                        air_mode = "CLIENT_INGRESS"
                    if air_mode == "CLIENT_INGRESS":
                        audio_device = AudioInputDevice(
                            name="Frontend Microphone (Client Ingress)",
                            hostapi="ClientIngress",
                            device_index=-1,
                            samplerate=16000,
                            channels=1,
                        )
                    else:
                        audio_device = AudioDeviceManager.get_input_device(caller="WakeWordService.start", purpose="wake_detection")
            self.detector = SamWakeWordEngine(audio_device=audio_device)
            self.detector.start()
            logger.info("[WakeWordService] Started successfully.")
            return True
        except Exception as exc:
            logger.error(f"[WakeWordService] Failed to start: {exc}")
            self.detector = None
            return False

    def stop(self) -> None:
        """Stop wake word detector."""
        if self.detector is not None and hasattr(self.detector, "stop"):
            self.detector.stop()

    def pause(self) -> None:
        """Pause wake word detection to release the microphone for another component."""
        if self.detector is not None:
            self.detector.pause()

    def resume(self) -> None:
        """Resume wake word detection, allowing it to re-acquire the microphone."""
        if self.detector is not None:
            self.detector.resume()

    def reset_scores(self) -> None:
        """Resets scores without wiping preprocessor feature buffers."""
        if self.detector is not None and hasattr(self.detector, "reset_scores"):
            self.detector.reset_scores()

    def reset(self, clear_preprocessor: bool = False) -> None:
        """Resets wake word detector state."""
        if self.detector is not None and hasattr(self.detector, "reset"):
            self.detector.reset(clear_preprocessor=clear_preprocessor)

    def wait_for_wake_word(self, should_stop=None) -> Optional[str]:
        if self.detector is None:
            return None
        res = self.detector.wait_for_wake_word(should_stop=should_stop)
        if res:
            self._last_detection_timestamp = time.time()
        return res

