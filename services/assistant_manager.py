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
from wakeword.supervisor import WakeWordSupervisor
from core.request_context import request_scope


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
        self.supervisor = None
        self._running = False

        # Conversation Mode attributes
        self.conversation_mode = False
        self.conversation_start_time = None
        self.last_interaction_time = None

        # Uptime and Greeting attributes
        self.start_time = time.time()
        self.last_greeting_time = None

        # Proactive Suggestion attributes
        self.active_suggestion = None
        from core.proactive_engine import ProactiveEngine
        self.proactive_engine = ProactiveEngine(self)

        # Project Tracker attributes
        from services.project_tracker import ProjectTracker
        self.project_tracker = ProjectTracker()

    def trigger_startup_greeting(self) -> None:
        """Triggers the startup greeting process in a background thread."""
        threading.Thread(
            target=self._run_startup_greeting,
            daemon=True,
            name="StartupGreetingThread"
        ).start()

    def _run_startup_greeting(self) -> None:
        """Executes context collection, dynamic greeting generation, speaking, and transitions to conversation mode."""
        cooldown = 1800.0
        try:
            settings = self.config.settings
            ww_cfg = settings.get("wake_words", {})
            cooldown = float(ww_cfg.get("greeting_cooldown", 1800.0))
        except Exception:
            pass

        now = time.time()
        if self.last_greeting_time is not None and (now - self.last_greeting_time) < cooldown:
            logger.info(f"[StartupGreeting] Skipping greeting due to cooldown ({now - self.last_greeting_time:.1f}s < {cooldown:.1f}s).")
            emit_event("IDLE")
            return

        self.last_greeting_time = now
        logger.info("[StartupGreeting] Starting startup greeting workflow...")
        
        emit_event("STARTUP_GREETING")

        from services.context_collector import SystemContextCollector
        collector = SystemContextCollector(assistant_start_time=self.start_time)
        context = collector.collect()
        
        # Load previous session summary
        latest_summary = get_memory().get_latest_session_summary()
        if latest_summary:
            context["session_summary"] = latest_summary
            
        # Resolve active project name
        self.project_tracker.resolve_active_project()
        context["active_project"] = self.project_tracker.active_project_name
        
        emit_event("SESSION_ANALYZED", {"context": context})

        from services.greeting_engine import GreetingEngine
        engine = GreetingEngine()
        greeting, source, duration = engine.generate_greeting(context)

        completed_event = threading.Event()
        self.speech.speak(greeting, completed_event)
        completed_event.wait()

        emit_event("GREETING_COMPLETED", {"greeting": greeting, "source": source, "duration": duration})

        self.start_conversation_mode()

    def get_conversation_timeout(self) -> float:
        """Gets configurable conversation mode timeout from settings. Default is 300.0 seconds."""
        try:
            settings = self.config.settings
            ww_cfg = settings.get("wake_words", {})
            return float(ww_cfg.get("conversation_mode_timeout", 300.0))
        except Exception as e:
            logger.warning(f"Error reading conversation_mode_timeout from config, using default 300s: {e}")
            return 300.0

    def start_conversation_mode(self) -> None:
        """Activates conversation mode and starts/resets the rolling inactivity timer."""
        if not self.conversation_mode:
            self.conversation_mode = True
            self.conversation_start_time = time.time()
            self.last_interaction_time = time.time()
            logger.info("[ConversationMode] Entering Conversation Mode.")
            emit_event("CONVERSATION_MODE_STARTED")
        else:
            self.last_interaction_time = time.time()
            logger.info("[ConversationMode] Resetting rolling inactivity timer.")
            emit_event("CONVERSATION_MODE_ACTIVE")

    def stop_conversation_mode(self, reason: str = "exit") -> None:
        """Exits conversation mode and logs the duration."""
        if self.conversation_mode:
            self.conversation_mode = False
            duration = 0.0
            if self.conversation_start_time:
                duration = time.time() - self.conversation_start_time
            
            logger.info(
                f"[ConversationMode] Exiting Conversation Mode. Reason: {reason} | "
                f"Conversation Duration: {duration:.2f}s"
            )
            
            # Emit WebSocket events
            emit_event("CONVERSATION_MODE_ENDED")
            emit_event("IDLE")
            
            self.conversation_start_time = None
            self.last_interaction_time = None

    def is_wakeword_running(self) -> bool:
        """Checks if the wake-word detector thread is alive."""
        if self.supervisor:
            health = self.supervisor.get_health()
            is_alive = health["status"] == "RUNNING"
        else:
            is_alive = False
        logger.info(f"[HealthCheck] Wake-word thread status: running={self._running}, alive={is_alive}")
        return self._running and is_alive

    def start(self) -> None:
        """Initializes services and sets active state upon frontend connection."""
        logger.info("[AssistantManager] Initializing services for active session...")
        self.lifecycle.start()
        
        # Start DesktopContextManager
        try:
            from core.desktop_context_manager import get_desktop_context_manager
            desktop_mgr = get_desktop_context_manager()
            desktop_mgr.start()
            
            # Subscribe EpisodicMemoryManager to context changes
            from memory.episodic_memory import get_episodic_memory_manager
            desktop_mgr.subscribe(get_episodic_memory_manager().handle_context_changed)
        except Exception as e:
            logger.error(f"Failed to start DesktopContextManager / subscribe EpisodicMemoryManager: {e}")

        # Initialize and start wake word background thread
        if self._running or (self.supervisor and self.is_wakeword_running()):
            logger.warning("[AssistantManager] Assistant is already running.")
            return

        try:
            if self.wake_word.start():
                self._running = True
                if self.supervisor is None:
                    self.supervisor = WakeWordSupervisor(self._run_loop)
                self.supervisor.start()
                logger.info("[AssistantManager] Wake-word detection thread started successfully via Supervisor.")
                if self.proactive_engine:
                    self.proactive_engine.start()
            else:
                logger.error("[AssistantManager] Failed to start wake word service.")
        except Exception as e:
            logger.error(f"Failed to start wake word service: {e}")

    def stop(self) -> None:
        """Deactivates session when frontend disconnects."""
        logger.info("[AssistantManager] Stopping active session...")
        if self.conversation_mode:
            self.stop_conversation_mode(reason="shutdown")
            
        # Stop DesktopContextManager
        try:
            from core.desktop_context_manager import get_desktop_context_manager
            get_desktop_context_manager().stop()
        except Exception as e:
            logger.error(f"Failed to stop DesktopContextManager: {e}")

        # Commit active episodic memory and compile daily memory summary on exit
        try:
            from memory.episodic_memory import get_episodic_memory_manager
            episodic_mgr = get_episodic_memory_manager()
            episodic_mgr.commit_current_episode("Assistant session ended")
            episodic_mgr.generate_daily_summary()
        except Exception as e:
            logger.error(f"[AssistantManager] Failed to compile daily memory summary: {e}")

        # Compile session summary on exit
        try:
            from services.session_summary_engine import SessionSummaryEngine
            SessionSummaryEngine.generate_summary(self.start_time, self.project_tracker.active_project_name)
        except Exception as e:
            logger.error(f"[AssistantManager] Failed to compile session summary: {e}")
            
        self.lifecycle.stop()
        self._running = False
        if self.supervisor:
            self.supervisor.stop()
        if self.proactive_engine:
            self.proactive_engine.stop()

    def _run_loop(self) -> None:
        """Background loop thread that waits for wake word, then triggers listening."""
        logger.info("[AssistantManager] Thread lifecycle: Starting wake-word detection loop.")
        while self._running:
            try:
                if self.conversation_mode:
                    # Check inactivity timeout before listening
                    elapsed = time.time() - self.last_interaction_time
                    timeout = self.get_conversation_timeout()
                    if elapsed >= timeout:
                        logger.info(f"[ConversationMode] Inactivity timeout: {elapsed:.2f}s >= {timeout:.2f}s")
                        self.stop_conversation_mode(reason="timeout")
                        continue
                    
                    logger.info("[ConversationMode] Active. Listening for follow-up command...")
                    self.listen_and_process()
                else:
                    logger.info("[WakeWord] Listening")
                    
                    # Stop condition: stops if manager is not running, or system state is not IDLE
                    def stop_condition():
                        from ws.events import get_system_state
                        return not self._running or get_system_state() != "IDLE"

                    wake_word = self.wake_word.wait_for_wake_word(should_stop=stop_condition)
                    
                    if not self._running:
                        break

                    if wake_word:
                        wake_received_time = time.time()
                        propagation_delta = (wake_received_time - self.wake_word.last_detection_timestamp) * 1000
                        logger.info("[Timing] Wake detected")
                        logger.info(
                            f"[WakeWord] Event received by AssistantManager: '{wake_word}' "
                            f"| Propagation Latency: {propagation_delta:.2f}ms"
                        )
                        
                        # Check if cooldown has expired for wake-up greeting
                        cooldown = 1800.0
                        try:
                            settings = self.config.settings
                            ww_cfg = settings.get("wake_words", {})
                            cooldown = float(ww_cfg.get("greeting_cooldown", 1800.0))
                        except Exception:
                            pass
                        
                        now = time.time()
                        if self.last_greeting_time is None or (now - self.last_greeting_time) >= cooldown:
                            logger.info("[WakeWord] Cooldown expired. Running wake greeting workflow...")
                            self.last_greeting_time = now
                            emit_event("STARTUP_GREETING")
                            
                            from services.context_collector import SystemContextCollector
                            collector = SystemContextCollector(assistant_start_time=self.start_time)
                            context = collector.collect()
                            
                            emit_event("SESSION_ANALYZED", {"context": context})
                            
                            from services.greeting_engine import GreetingEngine
                            engine = GreetingEngine()
                            greeting, source, duration = engine.generate_greeting(context)
                            
                            completed_event = threading.Event()
                            self.speech.speak(greeting, completed_event)
                            completed_event.wait()
                            
                            emit_event("GREETING_COMPLETED", {"greeting": greeting, "source": source, "duration": duration})
                            self.start_conversation_mode()
                            
                            logger.info("[Assistant] Entering LISTENING (Conversation Mode after wake greeting)")
                            self.listen_and_process()
                        else:
                            self.start_conversation_mode()
                            
                            settings = self.config.settings
                            ww_cfg = settings.get("wake_words", {})
                            response_enabled = ww_cfg.get("wake_response_enabled", True)
                            response_text = ww_cfg.get("wake_response_text", "Yes?")
                            
                            if response_enabled and response_text:
                                completed_event = threading.Event()
                                self.speech.speak(response_text, completed_event)
                                completed_event.wait()

                            logger.info("[Assistant] Entering LISTENING (Conversation Mode)")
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
        with request_scope():
            self._listen_and_process_impl()

    def _listen_and_process_impl(self) -> None:
        if not self.lifecycle.is_active:
            logger.warning("[AssistantManager] Attempted to listen, but lifecycle is not active.")
            return

        try:
            logger.info("[Timing] Listening started")
            command_text = self.speech.listen()
            
            if not command_text:
                logger.info("[AssistantManager] No command text heard or empty transcription.")
                if self.conversation_mode:
                    # In Conversation Mode, silence is natural, so do not prompt to repeat.
                    self._print_timing_report(llm_sec=0.0)
                    emit_event("CONVERSATION_MODE_ACTIVE")
                else:
                    completed_event = threading.Event()
                    self.speech.speak("I'm not sure I heard that correctly. Could you repeat?", completed_event)
                    completed_event.wait()
                    self._print_timing_report(llm_sec=0.0)
                    emit_event("IDLE")
                return

            if self.conversation_mode:
                self.last_interaction_time = time.time()
                logger.info("[ConversationMode] Resetting rolling inactivity timer due to command interaction.")

            self.process_text_pipeline(command_text)

            # Wait for all enqueued speech (from action execution) to complete
            completed_event = threading.Event()
            self.speech.speak("", completed_event)
            completed_event.wait()

            # Print timing report
            from core.llm_router import last_llm_sec
            self._print_timing_report(llm_sec=last_llm_sec)
            
            if self.conversation_mode:
                emit_event("CONVERSATION_MODE_ACTIVE")
            else:
                emit_event("IDLE")
        except Exception as e:
            logger.exception("[Assistant] Pipeline failure")
            completed_event = threading.Event()
            self.speech.speak("Something went wrong.", completed_event)
            completed_event.wait()
            self._print_timing_report(llm_sec=0.0)
            
            if self.conversation_mode:
                emit_event("CONVERSATION_MODE_ACTIVE")
            else:
                emit_event("IDLE")

    def process_text_pipeline(self, text: str) -> None:
        """Core command pipeline with workflow support."""
        with request_scope():
            self._process_text_pipeline_impl(text)

    def _process_text_pipeline_impl(self, text: str) -> None:
        """
        Core command pipeline with workflow support.
        
        Flow:
        Text → ConversationManager → CHAT (Speak, Return)
                                   → ACTION → WorkflowPlanner → WorkflowEngine → Executor
        """
        if not self.lifecycle.is_active:
            return

        logger.info(f"[AssistantManager] Processing: '{text}'")
        
        # Speech Recognized: Emit THINKING state
        emit_event("THINKING", {"text": text})

        # Intercept with ConversationManager
        from core.conversation_manager import get_conversation_manager
        conv_mgr = get_conversation_manager()
        conv_res = conv_mgr.process_message(text)
        
        if conv_res["classification"] == "CHAT":
            response_text = conv_res["response"]
            logger.info(f"[AssistantManager] Handled as CHAT. Response: {response_text}")
            
            # Speak the response
            completed_event = threading.Event()
            self.speech.speak(response_text, completed_event)
            completed_event.wait()
            
            # Record log
            get_memory().log(
                command=text,
                action="chat_response",
                params={"response": response_text},
                result="success"
            )
            return

        if conv_res["classification"] == "ACTION":
            logger.info(f"[AssistantManager] Handled as ACTION. Routing to ExecutiveAgent: '{text}'")
            from core.executive_agent import get_executive_agent
            get_executive_agent().set_goal(text)
            return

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
                
                action_name = direct_intent.get("app") or direct_intent.get("action")
                get_memory().log(
                    command=text,
                    action=action_name,
                    params=direct_intent,
                    result=status
                )
                conv_mgr.add_action(action_name)
                return

            # RuleEngine / Gemini fallback single command — also use direct path
            if "_resolved_result" in step:
                intent_result = step["_resolved_result"]
            else:
                # GEMINI_FALLBACK for single command
                intent_result = analyze_intent(text)
                
            if not intent_result:
                completed_event = threading.Event()
                self.speech.speak("I couldn't generate a response.", completed_event)
                completed_event.wait()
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
            conv_mgr.add_action(intent_result.action)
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
        conv_mgr.add_action("workflow")

    def speak_text(self, text: str) -> None:
        """TTS playback triggered by the event system."""
        if not self.lifecycle.is_active:
            return
            
        logger.info(f"[AssistantManager] Speaking text: {text}")
        completed_event = threading.Event()
        self.speech.speak(text, completed_event)
        completed_event.wait()
        emit_event("IDLE")

    def execute_last_intent(self) -> None:
        """Executes the last resolved intent again."""
        if not self.lifecycle.is_active:
            return
        if not self.last_intent:
            logger.warning("[AssistantManager] No last intent to execute.")
            completed_event = threading.Event()
            self.speech.speak("No command has been processed yet.", completed_event)
            completed_event.wait()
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
        
        completed_event = threading.Event()
        self.speech.speak("", completed_event)
        completed_event.wait()
        emit_event("IDLE")

    def _print_timing_report(self, llm_sec: float) -> None:
        """Collects and logs a complete pipeline timing report."""
        metrics = self.speech.get_last_metrics()
        wake_ms = getattr(self.wake_word.detector, "last_detection_time_ms", 0.0)
        listening_sec = metrics.get("speech_capture_sec", 0.0)
        whisper_sec = metrics.get("whisper_sec", 0.0)
        
        from speech.speech_worker import get_speech_worker
        tts_sec = getattr(get_speech_worker(), "last_tts_duration_sec", 0.0)
        
        total_sec = (wake_ms / 1000.0) + listening_sec + whisper_sec + llm_sec + tts_sec
        
        logger.info(
            f"\n[Timing] Timing Report:\n"
            f"Wake: {wake_ms:.0f} ms\n"
            f"Listening: {listening_sec:.1f} sec\n"
            f"Whisper: {whisper_sec:.1f} sec\n"
            f"LLM: {llm_sec:.1f} sec\n"
            f"TTS: {tts_sec:.1f} sec\n"
            f"Total: {total_sec:.1f} sec"
        )

    def trigger_proactive_suggestion(self, suggestion_text: str, score: float, category: str, trigger_reason: str) -> None:
        """
        Emits PROACTIVE_SUGGESTION event, speaks it, and waits for user confirmation.
        """
        logger.info(f"[Proactive] Triggering suggestion: '{suggestion_text}' (score: {score:.2f}, category: {category})")
        
        self.active_suggestion = {
            "text": suggestion_text,
            "score": score,
            "category": category,
            "trigger_reason": trigger_reason,
            "timestamp": time.time()
        }
        
        emit_event("PROACTIVE_SUGGESTION", {
            "text": suggestion_text,
            "score": score,
            "category": category,
            "trigger_reason": trigger_reason
        })
        
        completed_event = threading.Event()
        self.speech.speak(suggestion_text, completed_event)
        completed_event.wait()
        
        logger.info("[Proactive] Listening for voice response...")
        user_response = self.speech.listen_quick(timeout=5, phrase_time_limit=5)
        logger.info(f"[Proactive] Heard voice response: '{user_response}'")
        
        if not user_response:
            from ws.events import get_system_state
            if get_system_state() == "PROACTIVE_SUGGESTION":
                logger.info("[Proactive] No voice response heard. Staying in proactive suggestion state.")
            return
            
        self.handle_suggestion_response(user_response)

    def handle_suggestion_response(self, text: str) -> None:
        """
        Parses the voice response for suggestions.
        """
        from ws.events import get_system_state
        if get_system_state() != "PROACTIVE_SUGGESTION":
            return
            
        clean_text = text.lower().strip()
        positive_keywords = ["yes", "yeah", "sure", "ok", "okay", "accept", "do it", "please", "go ahead"]
        negative_keywords = ["no", "nope", "dismiss", "cancel", "don't", "dont", "skip", "reject"]
        
        if any(kw in clean_text for kw in positive_keywords):
            self.accept_suggestion()
        elif any(kw in clean_text for kw in negative_keywords):
            self.dismiss_suggestion()
        else:
            logger.info(f"[Proactive] Unrecognized response '{text}'. Doing nothing.")

    def accept_suggestion(self) -> None:
        """
        Handles user accepting the suggestion.
        """
        from ws.events import get_system_state
        if get_system_state() != "PROACTIVE_SUGGESTION":
            return
            
        logger.info("[Proactive] Suggestion accepted by user.")
        
        if self.active_suggestion:
            get_memory().log(
                command=self.active_suggestion["text"],
                action="proactive_suggestion_accepted",
                params={
                    "score": self.active_suggestion["score"],
                    "category": self.active_suggestion["category"],
                    "trigger_reason": self.active_suggestion["trigger_reason"]
                },
                result="accepted"
            )
            if hasattr(self, "proactive_engine") and self.proactive_engine:
                sugg_type = self.active_suggestion.get("category", "Reminder")
                self.proactive_engine.record_feedback(sugg_type, "accepted")
            
        emit_event("SUGGESTION_ACCEPTED")
        
        confirmation = "I'll start analyzing now." if self.active_suggestion and "log" in self.active_suggestion["text"].lower() else "Okay, let's do that."
        
        completed_event = threading.Event()
        self.speech.speak(confirmation, completed_event)
        completed_event.wait()
        
        self.active_suggestion = None
        self.start_conversation_mode()

    def dismiss_suggestion(self) -> None:
        """
        Handles user dismissing the suggestion.
        """
        from ws.events import get_system_state
        if get_system_state() != "PROACTIVE_SUGGESTION":
            return
            
        logger.info("[Proactive] Suggestion dismissed by user.")
        
        if self.active_suggestion:
            get_memory().log(
                command=self.active_suggestion["text"],
                action="proactive_suggestion_dismissed",
                params={
                    "score": self.active_suggestion["score"],
                    "category": self.active_suggestion["category"],
                    "trigger_reason": self.active_suggestion["trigger_reason"]
                },
                result="dismissed"
            )
            
            if hasattr(self, "proactive_engine") and self.proactive_engine:
                sugg_type = self.active_suggestion.get("category", "Reminder")
                self.proactive_engine.record_feedback(sugg_type, "dismissed")
                
        emit_event("SUGGESTION_DISMISSED")
        
        completed_event = threading.Event()
        self.speech.speak("No problem. I'll stay in the background.", completed_event)
        completed_event.wait()
        
        self.active_suggestion = None
        emit_event("IDLE")
