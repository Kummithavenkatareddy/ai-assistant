import threading
import time
import datetime
import json
from typing import Dict, Any, Optional, List
from logs.logger import logger
from ws.events import emit_event, get_system_state
from memory.memory_manager import get_memory
from services.context_collector import SystemContextCollector

try:
    import win32gui
    import win32api
    import win32process
except ImportError:
    win32gui = None
    win32api = None
    win32process = None


def is_fullscreen_active() -> bool:
    """
    Detects if the current active window is in fullscreen.
    Excludes desktop shell windows like Progman, WorkerW, and Shell_TrayWnd.
    """
    if win32gui is None or win32api is None:
        return False
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return False
            
        class_name = win32gui.GetClassName(hwnd)
        if class_name in ("Progman", "WorkerW", "Shell_TrayWnd"):
            return False
            
        # Get window rect
        rect = win32gui.GetWindowRect(hwnd)
        left, top, right, bottom = rect
        
        # Get screen dimensions
        screen_width = win32api.GetSystemMetrics(0)
        screen_height = win32api.GetSystemMetrics(1)
        
        # Check if window covers or exceeds the primary screen size
        if left <= 0 and top <= 0 and right >= screen_width and bottom >= screen_height:
            return True
    except Exception as e:
        logger.warning(f"[ProactiveEngine] Error detecting fullscreen window: {e}")
    return False


def is_gaming_or_presentation_active(foreground_app: str) -> bool:
    """
    Checks if gaming or presentation applications are active based on the window title.
    """
    if not foreground_app:
        return False
    app_lower = foreground_app.lower()
    
    # Check for presentation-related keywords
    presentation_keywords = ["powerpoint", "keynote", "google slides", "presenter view", "presentation"]
    for kw in presentation_keywords:
        if kw in app_lower:
            return True
            
    # Check for gaming-related keywords or common games
    game_keywords = ["steam", "epic games", "valorant", "cyberpunk", "minecraft", "fortnite", "game", "overlay"]
    for kw in game_keywords:
        if kw in app_lower:
            return True
            
    return False


def should_skip_suggestion(foreground_app: str) -> bool:
    """
    Returns True if a proactive suggestion should be skipped due to safety/non-intrusive rules:
    - Active speech recording or execution (assistant state is not IDLE)
    - Full-screen window active
    - Gaming or presentation active
    """
    state = get_system_state()
    if state != "IDLE":
        logger.debug(f"[ProactiveEngine] Skipping: Assistant state is {state} (not IDLE)")
        return True
        
    if is_fullscreen_active():
        logger.debug("[ProactiveEngine] Skipping: A full-screen window is active")
        return True
        
    if is_gaming_or_presentation_active(foreground_app):
        logger.debug(f"[ProactiveEngine] Skipping: Gaming or presentation active in '{foreground_app}'")
        return True
        
    return False


def check_recent_history_metrics() -> Dict[str, Any]:
    """
    Analyzes the last 10 interactions to detect repeated errors or repeated similar commands.
    """
    try:
        history = get_memory().history.recent(10)
    except Exception as e:
        logger.warning(f"[ProactiveEngine] Failed to read recent history: {e}")
        history = []
        
    repeated_errors_count = 0
    consecutive_errors = 0
    commands_list = []
    
    for entry in history:
        result = entry.get("result", "success")
        cmd = entry.get("command", "")
        
        if result in ("failure", "error", "unknown", "ai_unavailable", "dismissed"):
            # Note: count errors and dismissed suggestions
            repeated_errors_count += 1
            
        if cmd:
            commands_list.append(cmd.strip().lower())
            
    for entry in history:
        result = entry.get("result", "success")
        if result in ("failure", "error", "unknown", "ai_unavailable"):
            consecutive_errors += 1
        else:
            break
            
    command_frequencies = {}
    for cmd in commands_list:
        command_frequencies[cmd] = command_frequencies.get(cmd, 0) + 1
        
    most_repeated_command_count = max(command_frequencies.values()) if command_frequencies else 0
    
    return {
        "repeated_errors_count": repeated_errors_count,
        "consecutive_errors": consecutive_errors,
        "most_repeated_command_count": most_repeated_command_count,
        "raw_history": history
    }


def _clean_json_text(text: str) -> str:
    """Strips markdown code blocks from LLM responses."""
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        end_idx = len(lines) - 1
        for i in range(len(lines) - 1, 0, -1):
            if lines[i].strip() == "```":
                end_idx = i
                break
        text = "\n".join(lines[1:end_idx])
    return text.strip()


def ask_ai_general(prompt: str) -> str:
    """
    Queries active provider via AI Gateway, and falls back to Gemini if it fails.
    """
    import os
    import ai
    active_provider = os.getenv("AI_PROVIDER", "gemini").lower().strip()
    try:
        logger.info(f"[ProactiveEngine] Querying Gateway active provider: {active_provider}...")
        res = ai.generate_chat(prompt=prompt, provider=active_provider)
        return res["text"]
    except Exception as exc:
        logger.warning(f"[ProactiveEngine] Active provider {active_provider} query failed: {exc}. Trying Gemini fallback...")
        if active_provider != "gemini":
            try:
                res = ai.generate_chat(prompt=prompt, provider="gemini")
                return res["text"]
            except Exception as g_exc:
                logger.error(f"[ProactiveEngine] Gemini fallback failed: {g_exc}")
                raise g_exc
        raise exc


class CooldownManager:
    """
    Manages cooldown rules for proactive suggestions:
    - Maximum one proactive suggestion every 30 minutes.
    - Maximum three suggestions per day.
    - Dismissed suggestions should not reappear immediately.
    """
    def __init__(self) -> None:
        self.last_suggestion_time: float = 0.0
        self.suggestion_dates: List[str] = []
        self.dismissed_suggestions: List[str] = []

    def record_suggestion(self) -> None:
        now = time.time()
        self.last_suggestion_time = now
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        self.suggestion_dates.append(today)

    def is_cooldown_active(self, current_time: float) -> bool:
        if current_time - self.last_suggestion_time < 30 * 60:
            logger.info(f"[CooldownManager] Cooldown active: last suggestion was {current_time - self.last_suggestion_time:.1f}s ago (< 30m)")
            return True
            
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        todays_suggestions = [d for d in self.suggestion_dates if d == today]
        if len(todays_suggestions) >= 3:
            logger.info(f"[CooldownManager] Cooldown active: already sent {len(todays_suggestions)} suggestions today (limit 3)")
            return True
            
        return False

    def dismiss_suggestion(self, suggestion_text: str) -> None:
        self.dismissed_suggestions.append(suggestion_text)
        if len(self.dismissed_suggestions) > 10:
            self.dismissed_suggestions.pop(0)

    def is_recently_dismissed(self, suggestion_text: str) -> bool:
        for item in self.dismissed_suggestions:
            if item.strip().lower() == suggestion_text.strip().lower():
                return True
        return False


class ProactiveSuggestionEngine:
    """
    DEPRECATED: This class is obsolete and has been replaced by ProactiveEngine in core/proactive_engine.py.
    It is kept here solely for compatibility with existing tests in tests/test_proactive_intelligence.py.
    """
    def __init__(self, assistant_manager) -> None:
        self.assistant = assistant_manager
        self.cooldown = CooldownManager()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self.poll_interval = 60.0
        self.collector = SystemContextCollector(assistant_start_time=self.assistant.start_time)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="ProactiveSuggestionEngineThread"
        )
        self._thread.start()
        logger.info("[ProactiveEngine] Started proactive suggestion engine thread.")

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            logger.info("[ProactiveEngine] Stopped proactive suggestion engine thread.")

    def _run_loop(self) -> None:
        # Initial sleep before first check to allow system to initialize and startup greeting to complete
        initial_wait = 30.0
        if self._stop_event.wait(initial_wait):
            return
            
        while not self._stop_event.is_set():
            try:
                self.evaluate_and_trigger()
            except Exception as e:
                logger.error(f"[ProactiveEngine] Error in evaluation loop: {e}", exc_info=True)
            
            # Wait for next poll interval
            if self._stop_event.wait(self.poll_interval):
                break

    def evaluate_and_trigger(self) -> None:
        context = self.collector.collect()
        
        if should_skip_suggestion(context.get("foreground_app", "")):
            return
            
        now = time.time()
        if self.cooldown.is_cooldown_active(now):
            return
            
        history_metrics = check_recent_history_metrics()
        
        # LLM Suggestion Generation
        suggestion = self.generate_proactive_suggestion(context, history_metrics)
        if not suggestion:
            return
            
        if not suggestion.get("should_suggest", False):
            logger.debug(f"[ProactiveEngine] LLM decided not to suggest. Reason: {suggestion.get('trigger_reason')}")
            return
            
        score = suggestion.get("confidence_score", 0.0)
        if score < 0.75:
            logger.info(f"[ProactiveEngine] Suggestion discarded due to low confidence score ({score:.2f} < 0.75)")
            return
            
        suggestion_text = suggestion.get("suggestion_text", "")
        if not suggestion_text:
            return
            
        if self.cooldown.is_recently_dismissed(suggestion_text):
            logger.info(f"[ProactiveEngine] Suggestion was recently dismissed. Skipping.")
            return
            
        self.cooldown.record_suggestion()
        logger.info(f"[ProactiveEngine] Triggering suggestion with score {score:.2f}: {suggestion_text}")
        
        threading.Thread(
            target=self.assistant.trigger_proactive_suggestion,
            args=(suggestion_text, score, suggestion.get("category"), suggestion.get("trigger_reason")),
            daemon=True,
            name="TriggerProactiveSuggestionThread"
        ).start()

    def generate_proactive_suggestion(self, context: Dict[str, Any], history_metrics: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        recent_cmds_str = ""
        for entry in history_metrics["raw_history"][:5]:
            recent_cmds_str += f"- Command: '{entry.get('command')}', Action: '{entry.get('action')}', Result: '{entry.get('result')}'\n"
            
        prompt = f"""You are the proactive intelligence layer for the Buddy Assistant.
Your goal is to suggest a helpful intervention for the developer, Reddy, based on his current context.

Current Context:
- Active Application: {context.get('foreground_app', 'Desktop')}
- Open Project: {context.get('current_project', 'Unknown')}
- Running IDEs: {context.get('running_ides', [])}
- Browser Activity: {context.get('browser_activity', 'None')}
- Assistant Uptime: {context.get('assistant_uptime_sec', 0.0) / 3600:.2f} hours
- Time of Day: {context.get('time_of_day', 'day')}
- Current Date/Time: {context.get('date', '')} {context.get('time', '')}

Recent Command History (Newest First):
{recent_cmds_str}
- Consecutive errors: {history_metrics['consecutive_errors']}
- Repeated commands max count: {history_metrics['most_repeated_command_count']}

Triggering Rules:
Buddy may suggest when:
1. Application starts / project context is loaded (Project Continuation).
2. User returns after long inactivity.
3. User has been working continuously for extended periods (e.g. >= 1 hour).
4. User repeatedly encounters errors (consecutive_errors >= 2).
5. User repeatedly issues similar commands (max command count >= 3).

Categories:
- "Development Assistance": E.g. "Reddy, you've been debugging wake-word detection for almost an hour. Would you like me to review the latest logs and summarize potential issues?"
- "Project Continuation": E.g. "Last time we were working on desktop migration. Would you like to continue from where we stopped?"
- "Productivity Suggestions": E.g. "We've been coding for about two hours. Want me to summarize today's progress before we continue?"

Confidence Scoring System:
- 0.90 = highly relevant (extremely clear opportunity based on context/errors)
- 0.75 = relevant (reasonable helpful intervention)
- 0.50 = weak suggestion (generic suggestion, skip)
- 0.25 = ignore (no clear opportunity)

Safety Constraints (CRITICAL):
- Never pretend to know information you do not have.
- Never invent project history.
- Never fabricate observations.
- Only reference files, errors, or projects that are explicitly stated in the context or recent history.
- Address the user as "Reddy".

If you decide not to suggest anything (no clear opportunity), set "should_suggest" to false and confidence_score to 0.25.

Respond ONLY with a valid JSON object in the following format:
{{
  "should_suggest": true,
  "category": "Development Assistance",
  "confidence_score": 0.90,
  "suggestion_text": "Reddy, you've been debugging wake-word detection for almost an hour. Would you like me to review the latest logs?",
  "trigger_reason": "Repeated errors debugging wake-word detection"
}}
"""
        try:
            raw_res = ask_ai_general(prompt)
            cleaned = _clean_json_text(raw_res)
            return json.loads(cleaned)
        except Exception as e:
            logger.error(f"[ProactiveEngine] Failed to generate suggestion via LLM: {e}")
            return None
