from typing import Optional
from logs.logger import logger
from wakeword.detector import WakeWordDetector

class WakeWordService:
    def __init__(self) -> None:
        self.detector: Optional[WakeWordDetector] = None

    def start(self) -> bool:
        try:
            self.detector = WakeWordDetector()
            logger.info("[WakeWordService] Started successfully.")
            return True
        except Exception as exc:
            logger.error(f"[WakeWordService] Failed to start: {exc}")
            self.detector = None
            return False

    def wait_for_wake_word(self, should_stop=None) -> Optional[str]:
        if self.detector is None:
            return None
        return self.detector.wait_for_wake_word(should_stop=should_stop)
