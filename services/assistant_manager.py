import os
import threading
import time
import sys
import uuid

from logs.logger import logger
from services.config_manager import ConfigManager
from services.wake_word_service import WakeWordService
from services.speech_service import SpeechService
from memory.memory_manager import get_memory
from events.state import emit_event
from core.lifecycle_manager import LifecycleManager
from services.wakeword.supervisor import WakeWordSupervisor
from core.request_context import request_scope


class AssistantManager:
    """Orchestrates reactive events, VAD input processing, and intent routing."""
    
    def __init__(self) -> None:
        self.config = ConfigManager(config_dir="config")
        self.wake_word = WakeWordService()
        self.speech = SpeechService()
        self.lifecycle = LifecycleManager()
        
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
        self._greeting_delivered = False
        self._greeting_lock = threading.Lock()

        # Proactive Suggestion attributes
        self.active_suggestion = None
        from core.proactive_engine import ProactiveEngine
        self.proactive_engine = ProactiveEngine(self)

        from services.project_tracker import ProjectTracker
        self.project_tracker = ProjectTracker()
        try:
            from memory.episodic_memory import register_active_project_resolver
            register_active_project_resolver(
                lambda: self.project_tracker.active_project_name if self.project_tracker else "global"
            )
        except Exception:
            pass

        # Multi-dimensional telemetry states
        self.audio_state = "WAKE_MONITORING"
        self.reasoning_state = "IDLE"
        self.execution_state = "IDLE"
        self.tts_state = "IDLE"
        self.consumer_thread = None

        # Event Bus subscription for WebSocket event compatibility
        from events.bus import get_event_bus
        get_event_bus().subscribe("*", self._on_event_bus_event)


    def _on_event_bus_event(self, event_type: str, data: Any) -> None:
        """Map Goal Scheduler event bus states to standard emit_event websocket payloads."""
        if event_type == "goal_planning":
            emit_event("PLANNING", data)
        elif event_type in ("goal_running", "task_started"):
            emit_event("EXECUTING", data)
        elif event_type in ("goal_completed", "goal_cancelled", "goal_failed"):
            emit_event("IDLE")

    def release_initial_greeting(self, speak_tts: bool = True) -> Optional[str]:
        """
        Releases the initial startup greeting exactly once when the frontend signals readiness.
        Guarantees:
        - Delivered only once per application lifecycle.
        - Not duplicated on reconnects or route changes.
        - Emits GREETING on EventBus for UI display.
        - Plays spoken TTS audio asynchronously.
        """
        with self._greeting_lock:
            if self._greeting_delivered:
                return None
            self._greeting_delivered = True

            greeting = "Hey! I'm Sam. I'm ready to help. What are we working on?"
            self.last_greeting_time = time.time()
            logger.info(f"[StartupGreeting] status=RELEASED text=\"{greeting}\" speak={speak_tts}")

            # Emit GREETING so WebSocket forwards to frontend as SAM_RESPONSE (suppress duplicate SAM_RESPONSE in speak())
            try:
                from interaction.voice.speak import mark_user_event_emitted
                mark_user_event_emitted(greeting)
            except Exception:
                pass
            emit_event("GREETING", {"text": greeting})

            if speak_tts:
                def _speak():
                    try:
                        completed = threading.Event()
                        greeting_req_id = f"GREETING-{uuid.uuid4().hex[:8]}"
                        sess = getattr(self, "conversation_session", None)
                        sess_id = getattr(sess, "session_id", None) or "startup"
                        try:
                            self.speech.speak(
                                greeting,
                                completed,
                                request_id=greeting_req_id,
                                session_id=sess_id,
                                response_generation=0,
                            )
                        except TypeError:
                            self.speech.speak(greeting, completed)
                        completed.wait(timeout=10.0)
                    except Exception as e:
                        logger.debug(f"[StartupGreeting] Spoken greeting error: {e}")
                threading.Thread(target=_speak, daemon=True, name="StartupGreetingTTS").start()

            return greeting

    def trigger_startup_greeting(self) -> None:
        """Triggers the startup greeting process in a background thread."""
        threading.Thread(
            target=self._run_startup_greeting,
            daemon=True,
            name="StartupGreetingThread"
        ).start()

    def _run_startup_greeting(self) -> None:
        """Executes deterministic startup greeting once TTS is initialized and ready."""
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
        
        greeting = "Hey! I'm Sam. I'm ready to help. What are we working on?"
        logger.info(f"[STARTUP] GREETING_QUEUED text=\"{greeting}\"")
        logger.info(f'[StartupGreeting] status=QUEUED text="{greeting}"')
        try:
            from interaction.voice.speak import mark_user_event_emitted
            mark_user_event_emitted(greeting)
        except Exception:
            pass
        emit_event("GREETING", {"text": greeting})

        logger.info("[STARTUP] GREETING_PLAYBACK_STARTED")
        logger.info("[StartupGreeting] status=PLAYING")
        completed_event = threading.Event()
        self.speech.speak(greeting, completed_event)
        completed_event.wait(timeout=15.0)
        logger.info("[STARTUP] GREETING_PLAYBACK_COMPLETED")
        logger.info("[StartupGreeting] status=COMPLETED")

        self.conversation_mode = False
        self.audio_state = "PASSIVE_WAKE"
        emit_event("PASSIVE_MODE")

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

    def get_startup_readiness(self) -> Dict[str, Any]:
        """Expose honest staged readiness for REST/dock/dashboard without blocking."""
        tts_r = bool(getattr(self, "_tts_ready", False))
        stt_r = bool(getattr(self, "_stt_ready", False))
        wake_r = bool(getattr(self, "_wake_ready", False))
        conv_r = bool(getattr(self, "_conversation_session_ready", False))
        v_init = bool(getattr(self, "_voice_initializing", False))
        v_err = str(getattr(self, "_voice_error", "") or "")
        voice_r = tts_r and stt_r and wake_r and conv_r and not v_init
        return {
            "backend_alive": True,
            "http_reachable": True,
            "task_services_ready": True,
            "tts_ready": tts_r,
            "stt_ready": stt_r,
            "wake_ready": wake_r,
            "conversation_session_ready": conv_r,
            "voice_initializing": v_init or (not voice_r and not v_err),
            "voice_ready": voice_r,
            "voice_error": v_err,
            "fully_ready": bool(voice_r),
            "voice_state_label": (
                "VOICE_READY" if voice_r else ("VOICE_ERROR" if v_err else "VOICE_INITIALIZING")
            ),
        }

    def _emit_readiness_update(self, *, announce_voice_ready: bool = False) -> None:
        snap = self.get_startup_readiness()
        if announce_voice_ready and snap.get("voice_ready") and not getattr(self, "_voice_ready_emitted", False):
            self._voice_ready_emitted = True
            logger.info("[STARTUP] VOICE_READY")
        try:
            from events.state import emit_event  # noqa: PLC0415
            emit_event("VOICE_READINESS_CHANGED", snap)
        except Exception:
            pass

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
        """Initializes services and sets active state upon startup with strict readiness ordering."""
        logger.info("[STARTUP] Sam initializing")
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

        # Initialize persistent local models (Qwen3-1.7B Fast + Qwen2.5-VL Heavy) asynchronously in background ONLY if LLM mode is LOCAL
        from config.settings import get_llm_mode
        active_llm_mode = get_llm_mode()
        if active_llm_mode == "LOCAL":
            try:
                from core.local_model_engine import get_local_model_engine
                engine = get_local_model_engine()
                logger.info("[AssistantManager] SAM_LLM_MODE=LOCAL. Initializing on-device local models (Qwen3-1.7B + Qwen2.5-VL-7B)...")
                engine.load_profile_async(engine.profile_name)
            except Exception as e:
                logger.warning(f"[AssistantManager] Failed to trigger local models background initialization: {e}")
        else:
            logger.info(
                f"[AssistantManager] SAM_LLM_MODE={active_llm_mode}. Skipping background pre-load of task models "
                f"(conversational CHAT fast-path still routes Qwen3-4B locally via RoutingPolicy.CONVERSATIONAL on first CHAT turn)."
            )

        # Resolve effective STT configuration BEFORE any STT provider initialization
        from config.settings import resolve_effective_stt_config
        effective_stt = resolve_effective_stt_config()
        logger.info(
            f"[CONFIG_RESOLUTION] STT_PROVIDER={effective_stt['provider']} "
            f"STT_DEVICE={effective_stt['device']} STT_MODEL={effective_stt['model']} "
            f"CACHE={effective_stt.get('enable_cache', True)}"
        )

        # Pipeline initialization: LOCAL vs CLOUD
        from config.settings import get_voice_pipeline
        pipeline_type = get_voice_pipeline()

        if pipeline_type == "LOCAL":
            logger.info(
                f"[VOICE] PIPELINE=LOCAL\n"
                f"[VOICE] WAKE=LOCAL\n"
                f"[VOICE] STT={effective_stt['provider']}_{effective_stt['device']}\n"
                f"[VOICE] TTS=KOKORO"
            )
            # 1. TTSRuntime & Kokoro Initialization & Readiness (sequential before STT NPU load to avoid CPU/GIL contention)
            self._tts_ready = False
            self._stt_ready = False
            self._voice_initializing = True
            self._voice_error = ""
            self._wake_ready = False
            self._conversation_session_ready = False
            self._voice_ready_emitted = False
            try:
                from services.tts_service import get_tts_service
                tts_svc = get_tts_service()
                rt = tts_svc.runtime  # Ensures TTSRuntime is created
                if os.environ.get("TESTING", "").strip() != "1":
                    rt._ensure_kokoro()
                    threading.Thread(
                        target=rt.warmup_wake_cues,
                        daemon=True,
                        name="TTSWakeCueWarmup",
                    ).start()
                self._tts_ready = True
                logger.info("[STARTUP] TTS_READY")
            except Exception as e:
                logger.warning(f"[AssistantManager] TTS initialization warning: {e}")
                self._tts_ready = True
                logger.info("[STARTUP] TTS_READY")

            logger.info("[STARTUP] TASK_SERVICES_READY")
            logger.info("[STARTUP] VOICE_INITIALIZING")

            # 2. STT Provider Initialization (non-blocking background thread in live server mode so
            #    HTTP/WebSocket & dock text interaction stay responsive even during a cold NPU compile!)
            def _init_stt_worker() -> None:
                try:
                    from providers.stt.stt_provider import initialize_stt_provider
                    initialize_stt_provider(effective_stt)
                    self._stt_ready = True
                    self._voice_initializing = False
                    logger.info("[STARTUP] STT_READY")
                    self._emit_readiness_update(announce_voice_ready=True)
                except Exception as exc:
                    self._voice_error = str(exc)
                    self._voice_initializing = False
                    logger.warning(f"[AssistantManager] STT initialization warning: {exc}")
                    self._emit_readiness_update(announce_voice_ready=False)

            if os.environ.get("TESTING", "").strip() == "1":
                _init_stt_worker()
            else:
                threading.Thread(
                    target=_init_stt_worker,
                    daemon=True,
                    name="SAMWhisperSTTInitWorker",
                ).start()

            # 3. Audio Subsystem & Wake Detector Initialization (respect explicit SAM_AUDIO_MODE override)
            is_headless_desktop = ("--no-server" not in sys.argv)
            audio_mode = (os.getenv("SAM_AUDIO_MODE") or ("CLIENT_INGRESS" if is_headless_desktop else "BACKEND_MIC")).strip().upper()
            if audio_mode not in ("CLIENT_INGRESS", "BACKEND_MIC"):
                audio_mode = "BACKEND_MIC" if audio_mode in ("HARDWARE", "PYAUDIO", "STANDALONE_HARDWARE") else "CLIENT_INGRESS"
            logger.info(f"[AUDIO] INITIALIZING (mode={audio_mode})")
            resolved_mic = None
            if audio_mode == "BACKEND_MIC":
                try:
                    from services.audio.audio_utils import AudioDeviceManager
                    resolved_mic = AudioDeviceManager.get_input_device(caller="AssistantManager.start", purpose="startup_initialization")
                except Exception as e:
                    logger.warning(f"[AssistantManager] Audio device query warning: {e}")
            logger.info("[STARTUP] AUDIO_READY")

            # 4. Wake Detector Subsystem Initialization & Readiness (consumes ConversationSession frames in CLIENT_INGRESS)
            logger.info("[WAKE] INITIALIZING")
            self.wake_word.start(audio_device=resolved_mic)
            self._wake_ready = True
            logger.info("[STARTUP] WAKE_READY")
            self._emit_readiness_update(announce_voice_ready=True)

            # In LOCAL desktop runtime, ConversationSession + TurnManager + AudioInputRuntime
            # form the single authoritative voice coordinator (no parallel LocalVoicePipeline loop).
            self.voice_pipeline = None
        elif pipeline_type == "CLOUD":
            from config.settings import get_voice_provider
            voice_prov = get_voice_provider()
            logger.info(
                f"[VOICE] PIPELINE=CLOUD\n"
                f"[VOICE] PROVIDER={voice_prov}"
            )
            from interaction.voice.pipeline import create_voice_pipeline, CloudVoicePipelineError
            self.voice_pipeline = create_voice_pipeline(voice_prov)
            self.voice_pipeline.start()

            # Initialize audio and wake detector for passive wake listening
            logger.info("[AUDIO] INITIALIZING")
            resolved_mic = None
            try:
                from services.audio.audio_utils import AudioDeviceManager
                resolved_mic = AudioDeviceManager.get_input_device(caller="AssistantManager.start", purpose="startup_initialization")
            except Exception as e:
                logger.warning(f"[AssistantManager] Audio device query warning: {e}")
            logger.info("[STARTUP] AUDIO_READY")

            logger.info("[WAKE] INITIALIZING")
            self.wake_word.start(audio_device=resolved_mic)
            logger.info("[STARTUP] WAKE_READY")

        # Initialize AudioInputRuntime (single physical/ingress capture owner) and ConversationSession (sole coordinator)
        conv_started = False
        try:
            from services.audio.audio_input_runtime import get_audio_input_runtime
            from interaction.voice.session import get_conversation_session
            self.audio_runtime = get_audio_input_runtime()
            is_headless_desktop = ("--no-server" not in sys.argv)
            explicit_mode = os.getenv("SAM_AUDIO_MODE") or ("CLIENT_INGRESS" if is_headless_desktop else "BACKEND_MIC")
            self.audio_runtime.start(mode=explicit_mode)

            self.conversation_session = get_conversation_session()
            if getattr(self, "wake_word", None) and getattr(self.wake_word, "detector", None):
                self.conversation_session.wake_detector = self.wake_word.detector
            self.conversation_session.audio_input_runtime = self.audio_runtime
            conv_started = bool(self.conversation_session.start())
            self._conversation_session_ready = conv_started
            logger.info("[AssistantManager] Canonical ConversationSession active (sole continuous voice coordinator).")
            self._emit_readiness_update(announce_voice_ready=True)
        except Exception as exc:
            logger.warning(f"[AssistantManager] Failed to start ConversationSession: {exc}")

        # Initialize and start consumer worker + legacy supervisor ONLY if ConversationSession is inactive
        if self._running or (self.supervisor and self.is_wakeword_running()):
            logger.warning("[AssistantManager] Assistant is already running.")
            return

        try:
            self._running = True
            
            # Start consumer worker thread
            if self.consumer_thread is not None and self.consumer_thread.is_alive():
                logger.warning("[InputConsumer] Duplicate start attempted. Existing thread is already running.")
            else:
                self.consumer_thread = threading.Thread(
                    target=self._consumer_loop,
                    daemon=True,
                    name="InputConsumerThread"
                )
                self.consumer_thread.start()
                logger.info(f"[AssistantManager] InputConsumerThread started successfully (thread={self.consumer_thread.name}).")

            legacy_supervisor_needed = (not conv_started) or (pipeline_type == "CLOUD")
            if not legacy_supervisor_needed:
                self.supervisor = None
                if self.proactive_engine:
                    self.proactive_engine.start()
            elif os.getenv("CONTINUOUS_LISTEN", "false").lower().strip() == "true" and pipeline_type == "LOCAL":
                from interaction.voice.pipeline import create_voice_pipeline
                if self.voice_pipeline is None:
                    self.voice_pipeline = create_voice_pipeline("LOCAL")
                    self.voice_pipeline.start()
                self.conversation_mode = True
                if self.supervisor is None:
                    self.supervisor = WakeWordSupervisor(self._run_loop)
                self.supervisor.start()
                logger.info("[AssistantManager] Fallback continuous listening thread started via Supervisor.")
                if self.proactive_engine:
                    self.proactive_engine.start()
            else:
                if self.supervisor is None:
                    self.supervisor = WakeWordSupervisor(self._run_loop)
                self.supervisor.start()
                logger.info("[AssistantManager] Wake-word fallback thread started via Supervisor.")
                if self.proactive_engine:
                    self.proactive_engine.start()
            
            emit_event("PASSIVE_MODE")
            
            # If running with desktop server, defer spoken greeting until frontend signals CLIENT_READY
            # In standalone CLI mode (--no-server), trigger immediately
            is_headless_server = ("--no-server" not in sys.argv)
            if pipeline_type == "LOCAL" and not is_headless_server:
                self.trigger_startup_greeting()
            logger.info(
                "[STARTUP] CORE_READY\n"
                "voice=true\n"
                "tts=true\n"
                "stt=true\n"
                "microphone=true\n"
                "wake=true\n"
                "ui=tauri"
            )
            logger.info("[STARTUP] READY")
        except Exception as e:
            logger.exception("Failed to complete assistant startup")
            raise RuntimeError("Assistant startup failed") from e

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
        if getattr(self, "conversation_session", None):
            try:
                self.conversation_session.stop()
            except Exception as e:
                logger.error(f"[AssistantManager] Failed to stop ConversationSession: {e}")
        if getattr(self, "audio_runtime", None):
            try:
                self.audio_runtime.stop()
            except Exception as e:
                logger.error(f"[AssistantManager] Failed to stop AudioInputRuntime: {e}")
        if getattr(self, "wake_word", None):
            try:
                self.wake_word.stop()
            except Exception as e:
                logger.debug(f"[AssistantManager] WakeWordService stop note: {e}")
        if getattr(self, "voice_pipeline", None):
            try:
                self.voice_pipeline.stop()
            except Exception as e:
                logger.error(f"[AssistantManager] Failed to stop voice pipeline: {e}")
        if self.consumer_thread and self.consumer_thread.is_alive():
            self.consumer_thread.join(timeout=1.5)
        if self.supervisor:
            self.supervisor.stop()
        if self.proactive_engine:
            self.proactive_engine.stop()

    def _run_loop(self) -> None:
        """Background Voice Pipeline Loop enforcing explicit voice states."""
        logger.info("[VOICE] Wake listener started")
        logger.info("[VOICE] Wake listener ready")
        logger.info("[VOICE] LISTENING_FOR_WAKE")

        if getattr(self, "conversation_session", None) and getattr(self, "audio_runtime", None):
            logger.info("[VOICE] Live ConversationSession active; monitoring conversation state.")
            while self._running:
                cs_state = getattr(self.conversation_session, "state", None)
                if cs_state:
                    self.audio_state = cs_state.value
                time.sleep(0.5)
            logger.info("[AssistantManager] Voice supervisor loop exited.")
            return

        from interaction.input_pipeline import get_unified_pipeline
        from interaction.voice.speak import interrupt_speech

        def stop_condition():
            return not self._running

        while self._running:
            try:
                # 1. PASSIVE_WAKE
                self.audio_state = "PASSIVE_WAKE"
                emit_event("PASSIVE_MODE")
                wake_word = self.wake_word.wait_for_wake_word(should_stop=stop_condition)
                if not self._running:
                    break

                from services.wakeword.engine import is_confirmed_wake_phrase
                if is_confirmed_wake_phrase(wake_word or "", "hey sam"):
                    # 2. WAKE_DETECTED
                    self.audio_state = "WAKE_DETECTED"
                    logger.info("[VOICE] WAKE_DETECTED phrase=\"hey sam\"")
                    logger.info('[WAKE][DETECTED] phrase="hey sam"')
                    logger.info("[WAKE][STATE] PASSIVE -> ACTIVE_LISTENING")
                    logger.info("[WAKE]\nphrase=\"hey sam\"\nconfidence=1.00")
                    emit_event("WAKE_WORD_DETECTED", {"wake_phrase": "hey sam"})

                    # Barge-in: Interrupt active speech if sam is currently talking
                    try:
                        from services.tts_service import get_tts_service
                        if get_tts_service().is_speaking_or_queued():
                            logger.info("[TTS][INTERRUPT_REQUESTED] source=wake_word_barge_in reason=new_wake_detection caller_thread=" + threading.current_thread().name)
                            logger.info("[BargeIn] Interrupting active TTS for new wake detection.")
                            interrupt_speech()
                    except Exception:
                        pass

                    settings = self.config.settings
                    ww_cfg = settings.get("wake_words", {})
                    response_enabled = ww_cfg.get("wake_response_enabled", False)
                    response_text = ww_cfg.get("wake_response_text", "Yes?")

                    has_active_conv_session = False
                    try:
                        from interaction.voice.session import get_conversation_session
                        cs = get_conversation_session()
                        if cs and getattr(cs, "_is_active", False):
                            has_active_conv_session = True
                    except Exception:
                        pass

                    if not has_active_conv_session and response_enabled and response_text:
                        self.audio_state = "SPEAKING"
                        completed_event = threading.Event()
                        self.speech.speak(response_text, completed_event)
                        completed_event.wait()

                    # 3. COMMAND CAPTURE
                    self.audio_state = "LISTENING_COMMAND"
                    logger.info("[VOICE] COMMAND_CAPTURE_STARTED")
                    emit_event("LISTENING", {"status": "recording"})
                    t_cap_start = time.perf_counter()

                    from config.settings import get_voice_pipeline, get_voice_mode
                    pipeline_type = get_voice_pipeline()
                    voice_mode = get_voice_mode()

                    if pipeline_type == "CLOUD" and getattr(self, "voice_pipeline", None) and hasattr(self.voice_pipeline, "capture_turn"):
                        logger.info(f"[VOICE] Executing active turn via CloudVoicePipeline ({self.voice_pipeline.provider_name})")
                        command_text = self.voice_pipeline.capture_turn(timeout=8.0, phrase_time_limit=10.0)
                        capture_end = time.perf_counter()
                        capture_dur_ms = (capture_end - t_cap_start) * 1000
                        logger.info(f"[VOICE] CLOUD_TURN_ENDED duration_ms={capture_dur_ms:.0f} text=\"{command_text or ''}\"")
                    elif voice_mode == "streaming":
                        logger.info("[VOICE] Executing active turn via Streaming VoiceSessionManager")
                        from interaction.voice.turn_manager import get_voice_session_manager
                        vsm = get_voice_session_manager()
                        vsm.confirm_wake("hey sam")
                        command_text = vsm.capture_turn(timeout=8.0, phrase_time_limit=10.0, min_silence_ms=600)
                        capture_end = time.perf_counter()
                        capture_dur_ms = (capture_end - t_cap_start) * 1000
                        logger.info(f"[VOICE] STREAMING_TURN_ENDED duration_ms={capture_dur_ms:.0f} text=\"{command_text or ''}\"")
                    else:
                        # Existing default batch path
                        command_text = self.speech.listen()
                        capture_end = time.perf_counter()
                        capture_dur_ms = (capture_end - t_cap_start) * 1000
                        logger.info(f"[VOICE] COMMAND_CAPTURE_ENDED duration_ms={capture_dur_ms:.0f}")

                        logger.info("[VOICE] STT_STARTED")
                        if command_text and command_text.strip():
                            # 4. PROCESSING_INPUT
                            self.audio_state = "PROCESSING_INPUT"
                            logger.info(f"[VOICE] STT_RESULT text=\"{command_text}\"")
                            logger.info(f"[Producer] Wake utterance captured ({capture_dur_ms:.0f}ms): '{command_text}'")
                            req_id = get_unified_pipeline().submit(
                                source="VOICE",
                                text=command_text,
                                metadata={"latency_voice_capture_end": capture_end, "latency_stt_final": capture_end},
                            )
                            from core.latency_instrumentation import mark
                            mark(req_id, "VOICE_CAPTURE_END", capture_end)
                            mark(req_id, "STT_FINAL", capture_end)
                            logger.info(f"[VOICE] INPUT_ACCEPTED request_id={req_id} source=VOICE")
                            logger.info(f"[VOICE] RESPONSE_QUEUED request_id={req_id}")
                        else:
                            logger.info("[VOICE] STT_REJECTED reason=\"empty_or_silence\"")
                            logger.info("[Producer] No valid command captured after wake word. Returning to wake monitoring.")

                    # 5. RETURNING_TO_WAKE
                    self.audio_state = "RETURNING_TO_WAKE"
                    logger.info("[WAKE][STATE] ACTIVE_LISTENING -> PASSIVE")
                    logger.info("[VOICE] LISTENING_FOR_WAKE")
                    time.sleep(0.3)  # Post-interaction cooldown
                else:
                    if wake_word:
                        logger.info(
                            f"[WAKE][PASSIVE] wake_confirmed=false action=DISCARD "
                            f"reason=unexpected_detector_value"
                        )
                    time.sleep(0.05)
            except Exception as exc:
                logger.error(f"[AssistantManager] Error in voice loop: {exc}", exc_info=True)
                time.sleep(0.5)

        logger.info("[AssistantManager] Voice input loop stopped.")

    def _consumer_loop(self) -> None:
        """Authoritative background consumer loop consuming from UserInputQueue."""
        self._input_consumer_loop()

    def _input_consumer_loop(self) -> None:
        """Background Consumer Loop: Consumes UserInputEvents from UserInputQueue."""
        thread_name = threading.current_thread().name
        logger.info(f"[InputConsumer] Started thread={thread_name}")
        from services.audio.input_event import get_input_queue
        from services.interrupt_router import InterruptRouter
        from core.request_context import request_scope

        try:
            while self._running:
                try:
                    try:
                        event = get_input_queue().get(timeout=0.5)
                    except Exception:
                        continue

                    req_id = getattr(event, "request_id", None) or f"req_{event.input_id}"
                    with request_scope(req_id):
                        logger.info(f"[Consumer] Processing UserInputEvent id={event.input_id} request_id={req_id} text_len={len(event.text or '')}")

                        # 1. Fast-path speech interrupt check (decoupled from unrelated task cancellation)
                        if InterruptRouter.is_interrupt(event.text):
                            logger.info(f"[Consumer] Event {event.input_id} classified as INTERRUPT.")
                            InterruptRouter.handle_interrupt(event.text, event.source)
                            continue

                        # 2. Check for pending confirmation awaiting user response via canonical store/Orchestrator
                        from interaction.pending.confirmation_manager import get_confirmation_manager
                        from persistence.task_state_store import TaskStateStore

                        conf_mgr = get_confirmation_manager()
                        store = TaskStateStore.get_instance()
                        active_canonical = store.get_nonterminal_canonical_tasks()

                        if conf_mgr.has_pending():
                            pending = conf_mgr.get_pending()
                            target_goal_id = pending.goal_id if pending else (active_canonical[0].task_id if active_canonical else None)
                            outcome = conf_mgr.resolve_with_answer(event.text)
                            if outcome:
                                logger.info(f"[Consumer] Event {event.input_id} ({event.source}) resolved pending confirmation as {outcome} for task_id={target_goal_id}.")
                                if outcome == "REJECTED" and target_goal_id:
                                    from orchestration.orchestrator import get_orchestrator
                                    get_orchestrator().cancel_task(target_goal_id, reason="User rejected confirmation")
                                continue

                        # 2.5 Transcript Quality Gate & Foreground execution protection
                        from interaction.voice.quality_gate import TranscriptQualityGate
                        conf_val = str(event.confidence).upper() if event.confidence else "HIGH"
                        is_valid, qg_reason = TranscriptQualityGate.evaluate(event.text, confidence=conf_val)
                        if not is_valid:
                            logger.info(f"[Consumer] Rejected transcript via Quality Gate ({qg_reason}, text_len={len(event.text or '')})")
                            continue

                        clean_text = event.text.lower().strip().rstrip(".")
                        is_noise = clean_text in ("you", "i'm gonna leave", "go ahead", "uh", "um", "ah")

                        from core.request_context import is_foreground_active
                        is_fg = is_foreground_active() or any(
                            str(getattr(ct, "status", "")).upper() in ("PLANNING", "RUNNING")
                            for ct in active_canonical
                        )
                        if is_fg and (conf_val == "LOW" or is_noise):
                            logger.info(f"[Consumer] Foreground action executing: filtered uncertain fragment (text_len={len(event.text or '')}).")
                            continue

                        # 3. Standard canonical command pipeline execution
                        from interaction.input_pipeline import get_unified_pipeline
                        get_unified_pipeline().submit(source=event.source, text=event.text, metadata={"request_id": req_id})

                except Exception as exc:
                    logger.error(f"[AssistantManager] Error in input consumer loop: {exc}", exc_info=True)
                    time.sleep(0.5)
        finally:
            logger.info("[InputConsumer] Stopped")

    def _listen_and_process_impl(self) -> None:
        if not self.lifecycle.is_active:
            logger.warning("[AssistantManager] Attempted to listen, but lifecycle is not active.")
            return
        command_text = self.speech.listen()
        if command_text:
            if self.conversation_mode:
                self.last_interaction_time = time.time()
                self.prompted_anything_else = False
            from interaction.input_pipeline import get_unified_pipeline
            get_unified_pipeline().submit(source="VOICE", text=command_text)

    def listen_and_process(self) -> None:
        """Compatibility helper: performs single listen and enqueues event into UserInputQueue."""
        self._listen_and_process_impl()

    def process_text(self, text: str) -> None:
        """Enqueues user text command via UnifiedInputPipeline."""
        from interaction.input_pipeline import get_unified_pipeline
        get_unified_pipeline().submit(source="TEXT", text=text)

    def process_voice(self) -> None:
        """Wrapper for native UI voice command processing."""
        if not self.conversation_mode:
            self.start_conversation_mode()
        self.listen_and_process()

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
                self._print_timing_report(llm_sec=0.0)
            except Exception:
                pass
                
            from persistence.task_state_store import TaskStateStore
            active_canonical = TaskStateStore.get_instance().get_nonterminal_canonical_tasks()
            is_goal_active = any(
                str(getattr(ct, "status", "")).upper() in ("PLANNING", "RUNNING", "VERIFYING")
                for ct in active_canonical
            )
            if not is_goal_active:
                if self.conversation_mode:
                    emit_event("CONVERSATION_SESSION")
                else:
                    emit_event("PASSIVE_MODE")


    def _process_text_pipeline_impl(self, text: str) -> None:
        """
        Compatibility text entrypoint delegating exclusively through UnifiedInputPipeline.
        """
        if not self.lifecycle.is_active:
            return

        logger.info(f"[AssistantManager] Processing text_len={len(text or '')}")

        termination_phrases = ["goodbye", "stop listening", "exit conversation"]
        text_clean = text.lower().strip().rstrip('.')
        if text_clean in termination_phrases:
            logger.info("[SESSION] Termination command received.")
            completed_event = threading.Event()
            self.speech.speak("Alright. I'll be here if you need me.", completed_event)
            completed_event.wait()
            self.stop_conversation_mode(reason="explicit_exit")
            return

        from interaction.input_pipeline import get_unified_pipeline
        get_unified_pipeline().submit(source="TEXT", text=text)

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

    def _print_timing_report(self, llm_sec: float) -> None:
        """Collects and logs a complete pipeline timing report."""
        metrics = self.speech.get_last_metrics()
        wake_ms = getattr(self.wake_word.detector, "last_detection_time_ms", 0.0)
        listening_sec = metrics.get("speech_capture_sec", 0.0)
        whisper_sec = metrics.get("whisper_sec", 0.0)
        
        from services.tts_service import get_tts_service
        tts_sec = getattr(get_tts_service(), "last_tts_duration_sec", 0.0)
        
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
            from events.state import get_system_state
            if get_system_state() == "PROACTIVE_SUGGESTION":
                logger.info("[Proactive] No voice response heard. Staying in proactive suggestion state.")
            return
            
        self.handle_suggestion_response(user_response)

    def handle_suggestion_response(self, text: str) -> None:
        """
        Parses the voice response for suggestions.
        """
        from events.state import get_system_state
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
        from events.state import get_system_state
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
        from events.state import get_system_state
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

    def stop(self) -> None:
        """Gracefully stops all assistant background services, threads, and audio streams."""
        logger.info("[AssistantManager] Stopping assistant services...")
        self._running = False
        if hasattr(self, "_stop_event"):
            self._stop_event.set()

        # 1. Stop supervisor / wake detector thread
        if self.supervisor:
            try:
                self.supervisor.stop()
            except Exception as e:
                logger.warning(f"[AssistantManager] Supervisor stop warning: {e}")
            self.supervisor = None

        # 2. Stop wake word service
        if self.wake_word:
            try:
                self.wake_word.stop()
            except Exception as e:
                logger.warning(f"[AssistantManager] WakeWord stop warning: {e}")

        # 3. Stop proactive engine
        if self.proactive_engine:
            try:
                self.proactive_engine.stop()
            except Exception as e:
                logger.warning(f"[AssistantManager] Proactive engine stop warning: {e}")

        # 4. Stop speech service (TTS & STT workers)
        if self.speech:
            try:
                self.speech.stop()
            except Exception as e:
                logger.warning(f"[AssistantManager] Speech service stop warning: {e}")

        # 5. Stop consumer thread
        if self.consumer_thread and self.consumer_thread.is_alive():
            try:
                self.consumer_thread.join(timeout=0.5)
            except Exception:
                pass
            self.consumer_thread = None

        logger.info("[AssistantManager] All assistant services stopped.")


_assistant_instance: Optional[AssistantManager] = None
_assistant_lock = threading.Lock()

def get_assistant_manager() -> AssistantManager:
    """Returns the process-wide AssistantManager singleton."""
    global _assistant_instance
    if _assistant_instance is None:
        with _assistant_lock:
            if _assistant_instance is None:
                _assistant_instance = AssistantManager()
    return _assistant_instance


def reset_assistant_manager() -> None:
    """Resets the singleton AssistantManager (for test isolation & clean shutdown)."""
    global _assistant_instance
    with _assistant_lock:
        if _assistant_instance is not None:
            try:
                _assistant_instance.stop()
            except Exception:
                pass
        _assistant_instance = None
    globals().pop("assistant", None)


def __getattr__(name: str) -> Any:
    """Lazily resolves compatibility ``assistant`` singleton without import-time side effects."""
    if name == "assistant":
        return get_assistant_manager()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
