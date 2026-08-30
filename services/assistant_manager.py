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
        self.executor = ActionExecutor(self.speech, wake_word_service=self.wake_word)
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
        
        # Event Bus subscription for WebSocket event compatibility
        from core.event_bus import get_event_bus
        get_event_bus().subscribe("*", self._on_event_bus_event)

    def _on_event_bus_event(self, event_type: str, data: Any) -> None:
        """Map Goal Scheduler event bus states to standard emit_event websocket payloads."""
        if event_type == "goal_planning":
            emit_event("PLANNING", data)
        elif event_type in ("goal_running", "task_started"):
            emit_event("EXECUTING", data)
        elif event_type in ("goal_completed", "goal_cancelled", "goal_failed"):
            emit_event("IDLE")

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
        
        emit_event("GREETING")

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

        self.start_conversation_mode()

    def get_conversation_timeout(self) -> float:
        """Gets configurable conversation mode timeout from settings. Default is 15.0 seconds."""
        try:
            settings = self.config.settings
            ww_cfg = settings.get("wake_words", {})
            return float(ww_cfg.get("conversation_mode_timeout", 15.0))
        except Exception as e:
            logger.warning(f"Error reading conversation_mode_timeout from config, using default 15s: {e}")
            return 15.0

    def start_conversation_mode(self) -> None:
        """Activates conversation mode and starts/resets the rolling inactivity timer."""
        if not self.conversation_mode:
            self.conversation_mode = True
            self.conversation_start_time = time.time()
            self.last_interaction_time = time.time()
            self.prompted_anything_else = False
            logger.info("[SESSION] Started")
            emit_event("CONVERSATION_SESSION")
        else:
            self.last_interaction_time = time.time()
            self.prompted_anything_else = False
            logger.info("[SESSION] Resetting rolling inactivity timer.")
            emit_event("CONVERSATION_SESSION")

    def stop_conversation_mode(self, reason: str = "exit") -> None:
        """Exits conversation mode and logs the duration."""
        if self.conversation_mode:
            self.conversation_mode = False
            duration = 0.0
            if self.conversation_start_time:
                duration = time.time() - self.conversation_start_time
            
            logger.info(f"[SESSION] Ended (reason: {reason}) | Duration: {duration:.2f}s")
            
            # Emit PASSIVE_MODE state
            emit_event("PASSIVE_MODE")
            
            self.conversation_start_time = None
            self.last_interaction_time = None
            self.prompted_anything_else = False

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
        emit_event("BOOT")
        emit_event("INITIALIZING")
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

        # Initialize and start wake word background thread or continuous listening loop
        if self._running or (self.supervisor and self.is_wakeword_running()):
            logger.warning("[AssistantManager] Assistant is already running.")
            return

        try:
            import os
            continuous_listen = os.getenv("CONTINUOUS_LISTEN", "false").lower().strip() == "true"
            if continuous_listen:
                self._running = True
                self.conversation_mode = True
                if self.supervisor is None:
                    self.supervisor = WakeWordSupervisor(self._run_loop)
                self.supervisor.start()
                logger.info("[AssistantManager] Standalone continuous listening thread started via Supervisor.")
                if self.proactive_engine:
                    self.proactive_engine.start()
            else:
                if self.wake_word.start():
                    self._running = True
                    if self.supervisor is None:
                        self.supervisor = WakeWordSupervisor(self._run_loop)
                    self.supervisor.start()
                    logger.info("[AssistantManager] Wake-word detection thread started successfully via Supervisor.")
                    if self.proactive_engine:
                        self.proactive_engine.start()
                    emit_event("PASSIVE_MODE")
                else:
                    logger.error("[AssistantManager] Failed to start wake word service.")
            emit_event("PASSIVE_MODE")
        except Exception as e:
            logger.error(f"Failed to start supervisor loop: {e}")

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
            episodic_mgr.commit_current_episode("Assistant session ended", synchronous=True)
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
        import os
        continuous_listen = os.getenv("CONTINUOUS_LISTEN", "false").lower().strip() == "true"
        while self._running:
            try:
                if continuous_listen:
                    self.conversation_mode = True
                    logger.info("[ContinuousListen] Active. Listening for command...")
                    self.listen_and_process()
                elif self.conversation_mode:
                    # Check inactivity timeout before listening
                    elapsed = time.time() - self.last_interaction_time
                    timeout = self.get_conversation_timeout()
                    if elapsed >= timeout:
                        if not getattr(self, "prompted_anything_else", False):
                            logger.info(f"[ConversationMode] Timeout {elapsed:.1f}s. Asking 'Anything else?'")
                            self.prompted_anything_else = True
                            self.last_interaction_time = time.time() # Reset timer for response
                            
                            completed_event = threading.Event()
                            self.speech.speak("Anything else?", completed_event)
                            completed_event.wait()
                            
                            logger.info("[SESSION] Waiting for follow-up")
                            self.listen_and_process()
                        else:
                            logger.info("[SESSION] Timeout")
                            completed_event = threading.Event()
                            self.speech.speak("Alright. I'll be here if you need me.", completed_event)
                            completed_event.wait()
                            
                            self.stop_conversation_mode(reason="timeout")
                            continue
                    else:
                        logger.info("[SESSION] Waiting for follow-up")
                        self.listen_and_process()
                else:
                    logger.info("[WakeWord] Listening")
                    
                    # Stop condition: stops if manager is not running
                    def stop_condition():
                        return not self._running


                    wake_word = self.wake_word.wait_for_wake_word(should_stop=stop_condition)
                    
                    if not self._running:
                        break

                    if wake_word:
                        self.wake_word.pause()
                        import os
                        if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
                            print(f"\n\033[95m[WAKE]\033[0m\nDetected: {wake_word}\n")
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
                            emit_event("GREETING")
                            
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
        self.wake_word.pause()
        try:
            with request_scope():
                self._listen_and_process_impl()
        finally:
            if not self.conversation_mode:
                self.wake_word.resume()

    def _listen_and_process_impl(self) -> None:
        if not self.lifecycle.is_active:
            logger.warning("[AssistantManager] Attempted to listen, but lifecycle is not active.")
            return

        try:
            logger.info("[SESSION] Listening")
            logger.info("[Timing] Listening started")
            logger.info("[TRACE] VOICE_RECEIVED")
            command_text = self.speech.listen()
            if command_text:
                logger.info("[SESSION] Whisper complete")
                logger.info(f"[TRACE] TRANSCRIBED: {command_text}")
            
            if not command_text:
                logger.info("[AssistantManager] No command text heard or empty transcription.")
                if self.conversation_mode:
                    self._print_timing_report(llm_sec=0.0)
                    emit_event("CONVERSATION_SESSION")
                else:
                    completed_event = threading.Event()
                    self.speech.speak("I'm not sure I heard that correctly. Could you repeat?", completed_event)
                    completed_event.wait()
                    self._print_timing_report(llm_sec=0.0)
                    emit_event("PASSIVE_MODE")
                return

            if self.conversation_mode:
                self.last_interaction_time = time.time()
                self.prompted_anything_else = False
                logger.info("[ConversationMode] Resetting rolling inactivity timer due to command interaction.")

            # Run pipeline asynchronously in a background thread so VAD listening can resume immediately!
            threading.Thread(
                target=self.process_text_pipeline,
                args=(command_text,),
                daemon=True,
                name="VoiceCommandPipelineThread"
            ).start()
            
        except Exception as e:
            logger.exception("[Assistant] Pipeline failure")
            completed_event = threading.Event()
            self.speech.speak("Something went wrong.", completed_event)
            completed_event.wait()
            self._print_timing_report(llm_sec=0.0)
            
            from core.executive_agent import get_executive_agent
            is_goal_active = get_executive_agent().goal_status in ("PLANNING", "RUNNING")
            if not is_goal_active:
                if self.conversation_mode:
                    emit_event("CONVERSATION_SESSION")
                else:
                    emit_event("PASSIVE_MODE")


    def process_text(self, text: str) -> None:
        """Wrapper for native UI text command processing."""
        try:
            from speech.speech_worker import get_speech_worker
            get_speech_worker().interrupt()
        except Exception:
            pass
        try:
            from speech.listen import cancel_listening
            cancel_listening()
        except Exception:
            pass

        if not self.conversation_mode:
            self.start_conversation_mode()

        threading.Thread(
            target=self.process_text_pipeline,
            args=(text,),
            daemon=True,
            name="UIProcessTextThread"
        ).start()

    def process_voice(self) -> None:
        """Wrapper for native UI voice command processing."""
        try:
            from speech.speech_worker import get_speech_worker
            get_speech_worker().interrupt()
        except Exception:
            pass
        try:
            from speech.listen import cancel_listening
            cancel_listening()
        except Exception:
            pass

        if not self.conversation_mode:
            self.start_conversation_mode()

        threading.Thread(
            target=self.process_voice_action,
            daemon=True,
            name="UIProcessVoiceThread"
        ).start()

    def process_voice_action(self) -> None:
        """Process voice action initiated via button press."""
        self.last_interaction_time = time.time()
        self.prompted_anything_else = False
        self.listen_and_process()

    def process_text_pipeline(self, text: str) -> None:
        """Core command pipeline with workflow support."""
        with request_scope():
            self._process_text_pipeline_impl(text)
            
            # Wait for all enqueued speech (from action execution) to complete
            try:
                completed_event = threading.Event()
                self.speech.speak("", completed_event)
                completed_event.wait()
            except Exception:
                pass
                
            # Print timing report
            try:
                from core.llm_router import last_llm_sec, last_llm_sec_lock
                with last_llm_sec_lock:
                    llm_sec_val = last_llm_sec
                self._print_timing_report(llm_sec=llm_sec_val)
            except Exception:
                pass
                
            from core.executive_agent import get_executive_agent
            is_goal_active = get_executive_agent().goal_status in ("PLANNING", "RUNNING")
            if not is_goal_active:
                if self.conversation_mode:
                    emit_event("CONVERSATION_SESSION")
                else:
                    emit_event("PASSIVE_MODE")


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
        
        # Check for explicit session termination commands
        termination_phrases = ["goodbye", "stop listening", "exit conversation"]
        text_clean = text.lower().strip().rstrip('.')
        if text_clean in termination_phrases:
            logger.info(f"[SESSION] Termination command received: '{text}'")
            completed_event = threading.Event()
            self.speech.speak("Alright. I'll be here if you need me.", completed_event)
            completed_event.wait()
            self.stop_conversation_mode(reason="explicit_exit")
            return

        logger.info("[SESSION] Thinking")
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
            logger.info("[SESSION] Executing goal")
            acknowledgment = conv_res.get("response", "")
            if acknowledgment:
                completed_event = threading.Event()
                self.speech.speak(acknowledgment, completed_event)
                completed_event.wait()
            from core.executive_agent import get_executive_agent
            get_executive_agent().set_goal(text, plan=conv_res.get("plan", []))
            return

        # NOTE: ConversationManager always classifies as CHAT or ACTION.
        # If we reach here, it indicates an unexpected classification value.
        logger.error(f"[AssistantManager] Unexpected classification: {conv_res.get('classification')}")
        emit_event("PASSIVE_MODE")

    def speak_text(self, text: str) -> None:
        """TTS playback triggered by the event system."""
        if not self.lifecycle.is_active:
            return
            
        logger.info(f"[AssistantManager] Speaking text: {text}")
        completed_event = threading.Event()
        self.speech.speak(text, completed_event)
        completed_event.wait()
        if self.conversation_mode:
            emit_event("CONVERSATION_SESSION")
        else:
            emit_event("PASSIVE_MODE")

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
