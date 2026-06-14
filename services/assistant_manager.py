import threading
import time

from logs.logger import logger
from services.config_manager import ConfigManager
from services.wake_word_service import WakeWordService
from services.speech_service import SpeechService
from services.action_executor import ActionExecutor
from brain.planner import analyze_intent
from memory.memory_manager import get_memory

class AssistantManager:
    """Orchestrates the core listening and execution loop in a background thread."""
    
    def __init__(self) -> None:
        self.config = ConfigManager(config_dir="config")
        self.wake_word = WakeWordService()
        self.speech = SpeechService()
        self.executor = ActionExecutor(self.speech)
        
        self._running = False
        self._thread = None

    def start(self) -> None:
        """Start the background listening loop."""
        if self._running:
            return
            
        logger.info("[AssistantManager] Starting assistant...")
        
        if not self.wake_word.start():
            logger.error("Failed to initialize wake word detector.")
            return

        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="AssistantLoopThread")
        self._thread.start()
        
        self.speech.speak("Buddy is online")

    def stop(self) -> None:
        """Stop the background loop."""
        logger.info("[AssistantManager] Stopping assistant...")
        self._running = False
        if self._thread and self._thread.is_alive():
            # The wait_for_wake_word is blocking, so we can't join cleanly if it's waiting,
            # but daemon=True ensures the process will exit anyway.
            pass

    def _run_loop(self) -> None:
        while self._running:
            try:
                # 1. Wait for wake word (blocks until detected or timeout)
                wake_word = self.wake_word.wait_for_wake_word()
                if not self._running:
                    break
                if not wake_word:
                    continue

                logger.info(f"[Main] Wake word detected: {wake_word}")
                
                # 2. Acknowledge
                response_phrase = self.config.settings.get("wake_words", {}).get("response_phrase", "Yes?")
                self.speech.speak(response_phrase)

                # 3. Listen for command
                command_text = self.speech.listen()
                if not command_text:
                    continue

                # 4. Plan intent via Gemini
                intent_result = analyze_intent(command_text)
                if not intent_result:
                    continue

                # 5. Execute action (with Permission Engine checks built-in)
                status = self.executor.execute(intent_result, command_text)

                # 6. Log history to persistent memory
                get_memory().log(
                    command=command_text,
                    action=intent_result.action,
                    params=intent_result.params,
                    result=status
                )

            except Exception as exc:
                logger.error(f"[AssistantManager] Error in main loop: {exc}", exc_info=True)
                time.sleep(1)
