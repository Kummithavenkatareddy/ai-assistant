import threading
import time

from logs.logger import logger
from services.config_manager import ConfigManager
from services.wake_word_service import WakeWordService
from services.speech_service import SpeechService
from services.action_executor import ActionExecutor
from brain.planner import analyze_intent
from memory.memory_manager import get_memory
from ws.events import emit_event
from assistant.lifecycle_manager import LifecycleManager


class AssistantManager:
    """Orchestrates reactive events, VAD input processing, and intent routing."""
    
    def __init__(self) -> None:
        self.config = ConfigManager(config_dir="config")
        self.wake_word = WakeWordService()
        self.speech = SpeechService()
        self.executor = ActionExecutor(self.speech)
        self.lifecycle = LifecycleManager()
        
        self.last_intent = None
        self.last_raw_text = ""
        
        # Wake word thread attributes
        self._thread = None
        self._running = False

    def is_wakeword_running(self) -> bool:
        """Checks if the wake-word detector thread is alive."""
        is_alive = self._thread is not None and self._thread.is_alive()
        logger.info(f"[HealthCheck] Wake-word thread status: running={self._running}, alive={is_alive}")
        return self._running and is_alive

    def start(self) -> None:
        """Initializes services and sets active state upon frontend connection."""
        logger.info("[AssistantManager] Initializing services for active session...")
        self.lifecycle.start()
        
        # Initialize and start wake word background thread
        if self._running or (self._thread and self._thread.is_alive()):
            logger.warning("[AssistantManager] Assistant is already running.")
            return

        try:
            if self.wake_word.start():
                self._running = True
                self._thread = threading.Thread(target=self._run_loop, daemon=True, name="AssistantLoopThread")
                self._thread.start()
                logger.info("[AssistantManager] Wake-word detection thread started successfully.")
            else:
                logger.error("[AssistantManager] Failed to start wake word service.")
        except Exception as e:
            logger.error(f"Failed to start wake word service: {e}")

    def stop(self) -> None:
        """Deactivates session when frontend disconnects."""
        logger.info("[AssistantManager] Stopping active session...")
        self.lifecycle.stop()
        self._running = False

    def _run_loop(self) -> None:
        """Background loop thread that waits for wake word, then triggers listening."""
        logger.info("[AssistantManager] Thread lifecycle: Starting wake-word detection loop.")
        while self._running:
            try:
                logger.info("[WakeWord] Listening")
                
                # Stop condition: stops if manager is not running, or system state is not IDLE
                def stop_condition():
                    from ws.events import get_system_state
                    return not self._running or get_system_state() != "IDLE"

                wake_word = self.wake_word.wait_for_wake_word(should_stop=stop_condition)
                
                if not self._running:
                    break

                if wake_word:
                    logger.info(f"[WakeWord] Triggered: '{wake_word}'")
                    logger.info("[Assistant] Entering LISTENING")
                    
                    # Call listen_and_process sequentially to coordinate PyAudio microphone access.
                    self.listen_and_process()
                else:
                    # Brief sleep if returned None (e.g., yielded because state is not IDLE)
                    time.sleep(0.5)

            except Exception as exc:
                logger.error(f"[AssistantManager] Error in wake-word detection loop: {exc}", exc_info=True)
                time.sleep(1)

        logger.info("[AssistantManager] Thread lifecycle: Wake-word detection loop stopped.")

    def listen_and_process(self) -> None:
        """Triggers microphone VAD audio capture, transcribes, and routes the command."""
        if not self.lifecycle.is_active:
            logger.warning("[AssistantManager] Attempted to listen, but lifecycle is not active.")
            return

        logger.info("[AssistantManager] Listening triggered via event...")
        command_text = self.speech.listen()
        
        if not command_text:
            logger.info("[AssistantManager] No command text heard or timeout.")
            emit_event("IDLE")
            return

        self.process_text_pipeline(command_text)

    def process_text_pipeline(self, text: str) -> None:
        """
        Core command pipeline with workflow support.
        
        Flow:
        Text → WorkflowPlanner → WorkflowEngine → (per-step: IntentRouter/RuleEngine/Gemini → Executor)
        
        Single-command fast path:
        If workflow has exactly 1 step AND it's a direct IntentRouter match (OPEN_APP/SYSTEM_ACTION),
        the original fast path runs with zero workflow overhead.
        """
        if not self.lifecycle.is_active:
            return

        logger.info(f"[AssistantManager] Processing: '{text}'")
        
        # Speech Recognized: Emit THINKING state
        emit_event("THINKING", {"text": text})

        # 1. Compile workflow from text
        from core.workflow_planner import build_workflow
        workflow = build_workflow(text)

        if not workflow:
            logger.info("[AssistantManager] Empty workflow — nothing to execute.")
            emit_event("IDLE")
            return

        # 2. Single-command fast path (preserves existing latency for simple commands)
        if len(workflow) == 1:
            step = workflow[0]

            # IntentRouter direct match — use the original zero-overhead path
            if "_resolved_intent" in step:
                direct_intent = step["_resolved_intent"]
                logger.info(f"[IntentRouter] Matched: {direct_intent['type']} → Skipping LLM call (fast path)")
                self.last_intent = direct_intent
                self.last_raw_text = text

                emit_event("THINKING", {"source": "rule_engine"})

                if direct_intent["type"] == "OPEN_APP":
                    emit_event("EXECUTING", {"action": f"open_{direct_intent['app']}"})
                elif direct_intent["type"] == "SYSTEM_ACTION":
                    emit_event("EXECUTING", {"action": direct_intent["action"]})
                    
                status = self.executor.execute(direct_intent, text)
                
                get_memory().log(
                    command=text,
                    action=direct_intent.get("app") or direct_intent.get("action"),
                    params=direct_intent,
                    result=status
                )
                emit_event("IDLE")
                return

            # RuleEngine / Gemini fallback single command — also use direct path
            if "_resolved_result" in step:
                intent_result = step["_resolved_result"]
            else:
                # GEMINI_FALLBACK for single command
                intent_result = analyze_intent(text)
                
            if not intent_result:
                emit_event("IDLE")
                return

            self.last_intent = intent_result
            self.last_raw_text = text

            emit_event("THINKING", {"source": intent_result.source})
            emit_event("EXECUTING", {"action": intent_result.action})
            status = self.executor.execute(intent_result, text)

            get_memory().log(
                command=text,
                action=intent_result.action,
                params=intent_result.parameters,
                result=status
            )
            emit_event("IDLE")
            return

        # 3. Multi-step workflow execution
        logger.info(f"[AssistantManager] Multi-step workflow detected: {len(workflow)} steps")
        emit_event("THINKING", {"source": "workflow_planner"})

        from core.workflow_context import WorkflowContext
        from core.workflow_engine import execute_workflow

        context = WorkflowContext(total_steps=len(workflow))
        summary = execute_workflow(workflow, self.executor, context)

        # Update last_intent from the last successfully executed step
        for step in reversed(workflow):
            if context.get_status(step["step_id"]) == "DONE":
                if "_resolved_intent" in step:
                    self.last_intent = step["_resolved_intent"]
                elif "_resolved_result" in step:
                    self.last_intent = step["_resolved_result"]
                self.last_raw_text = step.get("source_text", text)
                break

        # Log the full workflow to memory
        get_memory().log(
            command=text,
            action="workflow",
            params={"steps": len(workflow), "summary": summary},
            result="complete"
        )
        emit_event("IDLE")

    def speak_text(self, text: str) -> None:
        """TTS playback triggered by the event system."""
        if not self.lifecycle.is_active:
            return
            
        logger.info(f"[AssistantManager] Speaking text: {text}")
        emit_event("SPEAKING", {"text": text})
        self.speech.speak(text)
        emit_event("IDLE")

    def execute_last_intent(self) -> None:
        """Executes the last resolved intent again."""
        if not self.lifecycle.is_active:
            return
        if not self.last_intent:
            logger.warning("[AssistantManager] No last intent to execute.")
            self.speech.speak("No command has been processed yet.")
            emit_event("IDLE")
            return

        logger.info(f"[AssistantManager] Re-executing last intent: {self.last_intent}")
        
        # Determine the action name for state updates
        action = ""
        if isinstance(self.last_intent, dict):
            if self.last_intent["type"] == "OPEN_APP":
                action = f"open_{self.last_intent['app']}"
            elif self.last_intent["type"] == "SYSTEM_ACTION":
                action = self.last_intent["action"]
        else:
            action = self.last_intent.action

        emit_event("EXECUTING", {"action": action})
        self.executor.execute(self.last_intent, self.last_raw_text)
        emit_event("IDLE")
