import json
import time
import os
import threading
from datetime import datetime
from typing import Optional, Dict, Any
from logs.logger import logger
from core.events import emit_event
from core.goal import GoalStatus

class ProactiveEngine:
    """sam's Attention System. Continuously monitors system context and decides if/when to speak proactively."""
    def __init__(self, assistant=None) -> None:
        self.assistant = assistant
        self.interruption_threshold: float = 0.70
        self.last_proactive_suggestion: Optional[Dict[str, Any]] = None
        self.last_initiative_times: Dict[str, float] = {}
        
        now = time.time()
        self.boot_time: float = now
        self.last_interruption_time: float = 0.0
        self.global_cooldown: float = 300.0  # 5 minutes
        self.startup_grace_period: float = 300.0  # 5 minutes minimum grace period after boot
        self._last_llm_attempt: float = now  # Initial 2-minute cooldown starts from boot
        self.has_user_interacted: bool = False
        
        self.running: bool = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        
        self._load_learning()

        global _engine
        with _engine_lock:
            if _engine is None:
                _engine = self

    def start(self) -> None:
        """Starts the proactive engine's background monitoring thread."""
        with self._lock:
            if not self.running:
                self.running = True
                self._stop_event.clear()
                self._thread = threading.Thread(
                    target=self._run_loop,
                    daemon=True,
                    name="ProactiveEngineThread"
                )
                self._thread.start()
                logger.info("[ProactiveEngine] Engine started.")

    def stop(self) -> None:
        """Stops the proactive engine's background monitoring thread."""
        with self._lock:
            if not self.running:
                return
            self.running = False
            self._stop_event.set()
            logger.info("[ProactiveEngine] Engine stopping...")
            
        if self._thread:
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                logger.warning("[ProactiveEngine] Monitoring thread did not terminate within timeout on stop().")

    def can_interrupt(self) -> bool:
        """Determines if sam is allowed to interrupt the user for a standard proactive suggestion."""
        now = time.time()
        # 1. Enforce global cooldown between suggestions
        if now - self.last_interruption_time < self.global_cooldown:
            return False
            
        return self.can_interrupt_urgent()

    def can_interrupt_urgent(self) -> bool:
        """Determines if sam is allowed to interrupt the user for an urgent system alert (bypasses global cooldown)."""
        from core.events import get_system_state, get_vad_active
        from core.request_context import is_foreground_active

        # 0. Foreground user request/action is currently running
        if is_foreground_active():
            logger.debug("[BACKGROUND][PROACTIVE] cannot interrupt: Foreground user action is active.")
            return False

        # 1. TTS is speaking
        if self.assistant and self.assistant.speech.is_speaking_or_queued():
            logger.debug("[BACKGROUND][PROACTIVE] cannot interrupt: TTS speaking or queued.")
            return False
            
        # 2. Whisper is recording or VAD is active
        _vad_active = get_vad_active()
        if _vad_active or get_system_state() == "LISTENING":
            logger.debug(f"[ProactiveEngine] cannot interrupt: vad_active={_vad_active}, state={get_system_state()}")
            return False
            
        # 3. System is thinking or executing an action
        if get_system_state() in ("THINKING", "EXECUTING"):
            logger.debug(f"[ProactiveEngine] cannot interrupt: state={get_system_state()}")
            return False
            
        # 4. ExecutiveAgent is planning, executing, or waiting for user/confirmation
        try:
            from core.executive_agent import get_executive_agent
            agent = get_executive_agent()
            exec_status = str(getattr(agent, "goal_status", "")).upper()
            if exec_status in ("PLANNING", "RUNNING", "EXECUTING", "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "PAUSED"):
                logger.debug(f"[ProactiveEngine] cannot interrupt: ExecutiveAgent status='{exec_status}'.")
                return False
            if hasattr(agent, "_lock") and hasattr(agent, "goals") and isinstance(agent.goals, dict):
                with agent._lock:
                    for g in agent.goals.values():
                        g_status = getattr(g, "status", "")
                        g_status_str = g_status.value if hasattr(g_status, "value") else str(g_status)
                        if g_status_str.upper() in (
                            "PLANNING", "RUNNING", "EXECUTING", "WAITING",
                            "WAITING_FOR_USER", "WAITING_CONFIRMATION", "PAUSED"
                        ):
                            logger.debug(f"[ProactiveEngine] cannot interrupt: active/waiting goal {getattr(g, 'goal_id', '')[:8]} with status '{g_status_str}'.")
                            return False
        except Exception:
            pass

        # 4b. ConfirmationManager has pending confirmation
        try:
            from core.confirmation_manager import get_confirmation_manager
            if get_confirmation_manager().has_pending():
                logger.debug("[ProactiveEngine] cannot interrupt: Confirmation is pending.")
                return False
        except Exception:
            pass

        # 5. LocalModelEngine is busy
        try:
            from core.local_model_engine import get_local_model_engine
            engine = get_local_model_engine()
            if getattr(engine, "_lock", None) and engine._lock.locked():
                logger.debug("[ProactiveEngine] cannot interrupt: LocalModelEngine is busy.")
                return False
        except Exception:
            pass

        return True


    def handle_user_input(self, text: str) -> None:
        """Checks if user input is positive or negative feedback to a recent suggestion."""
        self.has_user_interacted = True
        with self._lock:
            sugg = self.last_proactive_suggestion
            if not sugg or sugg.get("status") != "PENDING":
                return
                
            elapsed = time.time() - sugg["timestamp"]
            if elapsed > 30.0:
                self.last_proactive_suggestion = None
                return
                
            lower_text = text.lower().strip()
            positive_keywords = ["yes", "yeah", "sure", "ok", "okay", "please", "go ahead", "continue", "do that", "sounds good"]
            negative_keywords = ["no", "nope", "cancel", "stop", "don't", "dont", "skip", "shut up", "dismiss", "go away"]
            
            sig = sugg["type"]
            if any(kw in lower_text for kw in positive_keywords):
                self._record_feedback_locked(sig, "accepted")
                self.last_proactive_suggestion = None
            elif any(kw in lower_text for kw in negative_keywords):
                self._record_feedback_locked(sig, "dismissed")
                self.last_proactive_suggestion = None

    def record_feedback(self, initiative_type: str, outcome: str) -> None:
        """Public feedback recording function."""
        with self._lock:
            self._record_feedback_locked(initiative_type, outcome)

    def _record_feedback_locked(self, initiative_type: str, outcome: str) -> None:
        logger.info(f"[ProactiveEngine] Recording feedback for '{initiative_type}': {outcome}")
        if outcome == "accepted":
            self.interruption_threshold = max(0.40, self.interruption_threshold - 0.05)
        elif outcome == "dismissed":
            self.interruption_threshold = min(0.95, self.interruption_threshold + 0.05)
        elif outcome == "ignored":
            self.interruption_threshold = min(0.95, self.interruption_threshold + 0.02)
            
        self.interruption_threshold = round(self.interruption_threshold, 3)
        logger.info(f"[ProactiveEngine] New interruption threshold: {self.interruption_threshold}")
        self._save_learning()

    def _run_loop(self) -> None:
        # Wait 2.0s for startup stability, checking stop_event every 0.1s
        for _ in range(20):
            if self._stop_event.is_set():
                return
            time.sleep(0.1)

        while True:
            with self._lock:
                if not self.running:
                    break
                    
            try:
                # 1. Check for stale pending suggestions (ignored feedback)
                with self._lock:
                    sugg = self.last_proactive_suggestion
                    if sugg and sugg.get("status") == "PENDING":
                        if time.time() - sugg["timestamp"] > 30.0:
                            # Record ignored feedback while still holding the lock
                            self._record_feedback_locked(sugg["type"], "ignored")
                            self.last_proactive_suggestion = None
                            sugg = None  # Prevent re-processing below
                            
                # 2. Evaluate observations
                self._evaluate_observations()
            except Exception as e:
                logger.error(f"[ProactiveEngine] Monitoring loop error: {e}", exc_info=True)
                
            if self._stop_event.wait(5.0):
                break

    def _evaluate_observations(self) -> None:
        from core.desktop_context_manager import get_desktop_context_manager
        context = get_desktop_context_manager().context or {}
        now = time.time()
        
        # --- A. Urgent/Deterministic alerts ---
        if self.can_interrupt_urgent():
            # 1. Battery alert
            battery_str = context.get("battery", "")
            if "discharging" in battery_str.lower():
                try:
                    percent = int(''.join(filter(str.isdigit, battery_str)))
                    if percent < 20:
                        if self._check_cooldown("Battery alert", 1800.0):
                            if 0.95 > self.interruption_threshold:
                                self._speak_initiative("Battery alert", "Battery has dropped below 20%. I recommend plugging in.")
                                return
                except Exception:
                    pass

            # 2. Network alert
            network_status = context.get("network", "")
            if network_status.lower() == "offline":
                if self._check_cooldown("Network alert", 1200.0):
                    if 0.90 > self.interruption_threshold:
                        self._speak_initiative("Network alert", "The internet connection disappeared. I'll automatically switch to local models.")
                        return

            # 3. High CPU
            try:
                cpu_val = float(context.get("cpu", 0.0))
                if cpu_val > 90.0:
                    if self._check_cooldown("Warning", 1200.0):
                        if 0.85 > self.interruption_threshold:
                            self._speak_initiative("Warning", "I noticed CPU usage is very high. Should I close any intensive background processes?")
                            return
            except Exception:
                pass

        # --- B. Non-urgent suggestions ---
        if self.can_interrupt():
            # 1. Check whether proactive system is enabled
            from config.settings import is_proactive_enabled, is_proactive_startup_inference_allowed
            if not is_proactive_enabled():
                return

            # 2. Check startup grace period: strictly disallow unprompted background LLM queries during boot
            if (now - self.boot_time < self.startup_grace_period) and not is_proactive_startup_inference_allowed():
                logger.debug(
                    f"[ProactiveEngine] Within startup grace period ({now - self.boot_time:.1f}s < {self.startup_grace_period:.1f}s). Skipping proactive LLM check."
                )
                return

            # 3. Require at least one accepted user interaction before autonomous proactivity triggers
            if not self.has_user_interacted and not is_proactive_startup_inference_allowed():
                logger.debug("[ProactiveEngine] No user interaction yet since startup. Waiting for user command.")
                return

            # 4. General LLM-based proactivity query (throttled to once every 2 minutes)
            if now - self._last_llm_attempt >= 120.0:
                self._last_llm_attempt = now
                self._run_llm_proactivity_check(context, battery_str, network_status)

    def _run_llm_proactivity_check(self, context: dict, battery_str: str, network_status: str) -> None:
        from core.request_context import is_foreground_active, task_scope
        if is_foreground_active() or not self.can_interrupt():
            logger.debug("[BACKGROUND][PROACTIVE] Yielding immediately: foreground is active.")
            return

        history_str = ""
        try:
            from core.conversation_manager import get_conversation_manager
            conv_mgr = get_conversation_manager()
            hist = []
            for msg in conv_mgr.messages[-6:]:
                hist.append(f"{msg['role'].capitalize()}: {msg['content']}")
            history_str = "\n".join(hist)
        except Exception:
            pass
            
        time_now = datetime.now().strftime("%I:%M %p")
        
        prompt = f"""You are the Attention System for sam, a proactive desktop AI companion.
Your job is to evaluate current desktop metrics and decide if sam should proactively speak to Reddy.

sam must only speak if something is genuinely worth mentioning (importance * confidence > threshold).

Current Context:
- Foreground Application: {context.get('foreground_app')}
- Window Title: {context.get('window_title')}
- Workspace/Project Folder: {context.get('workspace')}
- Active File: {context.get('active_file')}
- Active Website/URL: {context.get('browser_url')}
- Music (Spotify): {context.get('music')}
- Battery: {battery_str}
- CPU Usage: {context.get('cpu')}%
- RAM Usage: {context.get('ram')}%
- Network status: {network_status}
- Current Time: {time_now}
- Recent Conversation History:
{history_str or 'None'}

Supported Initiative Types:
- Workspace continuation
- Coding suggestion
- Reminder
- Research suggestion
- Break reminder
- Context question
- Conversation starter
- Humorous observation
- Positive encouragement
- Productivity suggestion

CRITICAL DIRECTIVE: Do NOT report, guess, or announce that any external action or user goal (e.g. sending a message, running code, opening apps) succeeded or made progress. Action completions and execution progress are handled strictly by authoritative goal execution event handlers.

Respond ONLY with a JSON object in the following format:
{{
  "should_speak": true, // or false if everything is normal and sam should remain silent
  "initiative_type": "InitiativeType",
  "text": "Exact text sam will speak (e.g. 'I see you're watching a Python tutorial. Should I summarize it while you watch?').",
  "importance": 0.8, // Float between 0.0 and 1.0
  "confidence": 0.9, // Float between 0.0 and 1.0
  "reasoning": "Brief rationale for this decision."
}}
"""
        try:
            import providers.llm as ai
            from services.proactive_suggestion_engine import _clean_json_text
            with task_scope(
                is_foreground=False,
                source="BACKGROUND",
                trigger="PROACTIVE_TASK",
                user_initiated=False,
                reason="proactive_attention_evaluation"
            ) as bg_scope:
                chat_res = ai.generate_chat(
                    prompt=prompt,
                    policy="cloud_agent",
                    request_id=bg_scope["request_id"],
                    source="BACKGROUND",
                    trigger="PROACTIVE_TASK",
                    user_initiated=False,
                    reason="proactive_attention_evaluation"
                )
                raw_res = chat_res.get("text", "")
            cleaned = _clean_json_text(raw_res)
            res = json.loads(cleaned)
            
            if res.get("should_speak", False):
                sig = res.get("initiative_type", "Reminder")
                text = res.get("text", "")
                importance = float(res.get("importance", 0.5))
                confidence = float(res.get("confidence", 0.5))
                
                # HARD INVARIANT: ProactiveEngine must NEVER announce goal/action progress or completion
                if sig.lower() in ("goal progress", "action completion", "achievement recognition") or "goal" in sig.lower():
                    logger.warning(f"[ProactiveEngine] Suppressed disallowed initiative type from LLM: {sig}")
                    return

                lower_text = text.lower()
                completion_keywords = [
                    "sent that", "sent the", "i've sent", "i have sent",
                    "completed the", "finished the", "opened the", "message sent",
                    "sent a message", "sent your message", "delivered the message",
                    "i sent", "i've executed", "i executed"
                ]
                if any(kw in lower_text for kw in completion_keywords):
                    logger.warning(f"[ProactiveEngine] Suppressed hallucinated action completion speech: '{text}'")
                    return

                cooldown_durations = {
                    "Greeting": 86400.0,
                    "Workspace continuation": 3600.0,
                    "Coding suggestion": 1800.0,
                    "Research suggestion": 1800.0,
                    "Break reminder": 2700.0,
                    "Context question": 1200.0,
                    "Conversation starter": 1800.0,
                    "Humorous observation": 1800.0,
                    "Positive encouragement": 1800.0,
                    "Productivity suggestion": 1800.0,
                    "Warning": 1200.0,
                    "Reminder": 1200.0
                }
                dur = cooldown_durations.get(sig, 1200.0)
                
                if self._check_cooldown(sig, dur):
                    score = importance * confidence
                    if score > self.interruption_threshold:
                        self._speak_initiative(sig, text)
        except Exception as e:
            logger.error(f"[ProactiveEngine] LLM proactive check failed: {e}")

    def _check_cooldown(self, initiative_type: str, duration: float) -> bool:
        with self._lock:
            last_time = self.last_initiative_times.get(initiative_type, 0.0)
        elapsed = time.time() - last_time
        return elapsed >= duration

    def _speak_initiative(self, initiative_type: str, text: str) -> None:
        # HARD INVARIANT: ProactiveEngine must NEVER announce goal/action progress or completion
        if initiative_type.lower() in ("goal progress", "action completion", "achievement recognition") or "goal" in initiative_type.lower():
            logger.warning(f"[ProactiveEngine] Blocked speaking disallowed initiative type: {initiative_type}")
            return

        lower_text = text.lower()
        completion_keywords = [
            "sent that", "sent the", "i've sent", "i have sent",
            "completed the", "finished the", "opened the", "message sent",
            "sent a message", "sent your message", "delivered the message",
            "i sent", "i've executed", "i executed"
        ]
        if any(kw in lower_text for kw in completion_keywords):
            logger.warning(f"[ProactiveEngine] Blocked speaking hallucinated action completion: '{text}'")
            return

        logger.info(f"[ProactiveEngine] Speaking initiative '{initiative_type}': '{text}'")
        
        # 1. Update status and cooldown trackers
        now = time.time()
        with self._lock:
            self.last_initiative_times[initiative_type] = now
            self.last_interruption_time = now
            self.last_proactive_suggestion = {
                "type": initiative_type,
                "text": text,
                "timestamp": now,
                "status": "PENDING"
            }
            self._save_learning()
            
        # 2. Trigger speech (non-blocking — do NOT wait for TTS completion
        #    to avoid blocking the observation thread from detecting urgent alerts)
        if self.assistant:
            self.assistant.speech.speak(text)

    def _load_learning(self) -> None:
        path = "logs/proactive_learning.json"
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.interruption_threshold = float(data.get("threshold", 0.70))
                    self.last_initiative_times = data.get("cooldowns", {})
            except Exception:
                pass
                
    def _save_learning(self) -> None:
        path = "logs/proactive_learning.json"
        try:
            os.makedirs("logs", exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({
                    "threshold": self.interruption_threshold,
                    "cooldowns": self.last_initiative_times
                }, f, indent=2)
        except Exception as e:
            logger.error(f"[ProactiveEngine] Failed to save learning: {e}")

_engine: Optional[ProactiveEngine] = None
_engine_lock = threading.Lock()

def get_proactive_engine() -> ProactiveEngine:
    """Returns the shared global ProactiveEngine instance."""
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                from services.assistant_manager import assistant
                if getattr(assistant, "proactive_engine", None):
                    _engine = assistant.proactive_engine
                else:
                    _engine = ProactiveEngine(assistant)
    return _engine
