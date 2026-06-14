import time
from logs.logger import logger
from security.permission_manager import get_permission_manager, RiskLevel
from services.speech_service import SpeechService

from actions import app_actions, terminal_actions, vision_actions
from browser import browser_controller
from whatsapp import sender as wa_sender
from memory.memory_manager import get_memory

class ActionExecutor:
    """Executes validated intents after passing them through the Permission Engine."""

    def __init__(self, speech_service: SpeechService) -> None:
        self.speech = speech_service
        self.permissions = get_permission_manager()

    def execute(self, result, raw_text: str = "") -> str:
        action = result.action
        params = result.params

        # 1. Evaluate Risk
        perm_result = self.permissions.evaluate(action, params)
        
        if not perm_result.is_allowed:
            logger.warning(f"[ActionExecutor] Blocked: {perm_result.reason}")
            self.speech.speak("That action is blocked for security reasons.")
            return "blocked"

        # 2. Handle Confirmation
        if perm_result.risk == RiskLevel.CONFIRMATION_REQUIRED:
            if action == "whatsapp_send":
                contact_name = params.get("contact", "")
                message = params.get("message", "")
                self.speech.speak(f"I am about to send: {message} to {contact_name}. Say yes to confirm.")
            elif action == "terminal_run":
                command = params.get("command", "")
                self.speech.speak(f"I am about to execute: {command}. Proceed?")
            else:
                self.speech.speak("This action requires confirmation. Proceed?")

            answer = self.speech.listen_quick()
            if "yes" not in answer.lower():
                logger.info(f"[ActionExecutor] User cancelled execution (heard: {answer!r}).")
                self.speech.speak("Action cancelled.")
                return "cancelled"

        # 3. Route to specific handlers
        try:
            return self._route_action(action, params)
        except Exception as exc:
            logger.error(f"[ActionExecutor] Error executing {action}: {exc}")
            self.speech.speak("I encountered an error executing that command.")
            return "error"

    def _route_action(self, action: str, params: dict) -> str:
        if action == "open_app":
            target = params.get("target", "")
            display = app_actions.get_display_name(target)
            self.speech.speak(f"Opening {display}")
            ok = app_actions.open_app(target)
            if not ok:
                self.speech.speak(f"Sorry, I couldn't open {display}.")
            return "success" if ok else "failure"

        elif action == "close_app":
            target = params.get("target", "")
            display = app_actions.get_display_name(target)
            self.speech.speak(f"Closing {display}")
            ok = app_actions.close_app(target)
            if not ok:
                self.speech.speak(f"Sorry, I couldn't close {display}.")
            return "success" if ok else "failure"

        elif action == "browser_open":
            url = params.get("url", "")
            self.speech.speak(f"Opening {url}")
            ok = browser_controller.open_url(url)
            if not ok:
                self.speech.speak(f"Sorry, I couldn't open {url}.")
            return "success" if ok else "failure"

        elif action == "browser_search":
            engine = params.get("engine", "google")
            query = params.get("query", "")
            self.speech.speak(f"Searching {engine} for {query}")
            ok = browser_controller.search(engine, query)
            if not ok:
                self.speech.speak(f"Sorry, I couldn't search {engine} for that.")
            return "success" if ok else "failure"

        elif action == "whatsapp_send":
            contact_name = params.get("contact", "")
            message = params.get("message", "")
            ok, status_msg = wa_sender.send_message(contact_name, message)
            self.speech.speak(status_msg)
            return "success" if ok else "failure"

        elif action == "terminal_run":
            command = params.get("command", "")
            self.speech.speak(f"Executing {command}...")
            success, output = terminal_actions.execute_command(command)
            
            # Truncate output
            max_speak_len = 100
            clean_output = output.replace("\n", " ")
            if len(clean_output) > max_speak_len:
                spoken_output = clean_output[:max_speak_len] + "... (output truncated)"
            else:
                spoken_output = clean_output
                
            status_word = "succeeded" if success else "failed"
            self.speech.speak(f"Command {status_word}. {spoken_output}")
            return "success" if success else "failure"

        elif action == "memory_store":
            category = params.get("category", "")
            key      = params.get("key", "")
            value    = params.get("value", "")
            ok, msg  = get_memory().remember(category, key, value)
            self.speech.speak(msg)
            return "success" if ok else "failure"

        elif action == "memory_recall":
            query  = params.get("query", "")
            answer = get_memory().recall(query)
            self.speech.speak(answer)
            return "success"

        elif action == "memory_forget":
            category = params.get("category", "")
            key      = params.get("key", "")
            ok, msg  = get_memory().forget(category, key)
            self.speech.speak(msg)
            return "success" if ok else "failure"

        elif action == "screen_analyze":
            question = params.get("question", "What is on my screen?")
            self.speech.speak("Taking a look at your screen...")
            answer = vision_actions.understand_screen(question)
            self.speech.speak(answer)
            return "success"

        elif action == "unknown":
            reason = params.get("reason", "")
            logger.info(f"Unknown intent: {reason}")
            self.speech.speak("Sorry, I didn't understand that command.")
            return "unknown"

        else:
            logger.warning(f"No executor for action: '{action}'")
            self.speech.speak("I don't know how to do that yet.")
            return "unhandled"
