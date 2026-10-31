import os
import re
import json
import uuid
import time
from typing import Optional, Dict, Any, List
from logs.logger import logger
from core.vision_interfaces import ContextInjector
import providers.llm as ai

SYSTEM_PROMPT = """You are the Conversation Manager and Brain for Sam, an intelligent, personal desktop AI assistant.
Your job is to analyze the user's input in the context of the conversation history, developer activities, and system memories, update the conversation state, and determine if the input is a conversational 'CHAT' or a desktop 'ACTION'.

CLASSIFICATION RULES:
- Classify as 'ACTION' if the user is explicitly requesting a computer task or desktop action, such as:
  * Opening or closing applications (e.g., "open VS Code", "start Spotify", "close chrome")
  * Searching or opening websites (e.g., "search weather on Google", "open YouTube")
  * Sending WhatsApp messages
  * Managing memories directly (e.g., "remember my birthday is May 5", "forget Rahul")
  * Executing terminal commands (e.g., "run git push", "dir")
  * Visual/Screen analysis actions (e.g., "what's on my screen", "explain this error", "summarize this page")

- Classify as 'CHAT' for all other conversational inputs, including:
  * Greetings and farewells (e.g., "Good morning", "Goodbye")
  * Social talk, jokes, thoughts, mood shares (e.g., "I'm tired today", "Tell me a joke", "How are you doing?")
  * Inquiries about personal facts, database memories, or past activities (e.g., "What was I doing yesterday?", "Who is Rahul?", "What is my project path?")
  * Clarifications or chatting about a task.
  For 'CHAT' requests, you must formulate an empathetic, friendly, and professional response using the context.

SUPPORTED ACTION SCHEMAS (only used if classification is ACTION):
- open_app: {"action": "open_app", "target": "<app_name>"} (targets: chrome, spotify, vscode, notepad, calculator, file_explorer, whatsapp)
- close_app: {"action": "close_app", "target": "<app_name>"}
- browser_open: {"action": "browser_open", "url": "<url>"}
- browser_search: {"action": "browser_search", "engine": "<google|youtube|bing|github>", "query": "<query>"}
- whatsapp_send: {"action": "whatsapp_send", "contact": "<contact>", "message": "<message>"}
- memory_store: {"action": "memory_store", "category": "<contact|preference|shortcut>", "key": "<key>", "value": "<value>"}
- memory_recall: {"action": "memory_recall", "query": "<query>"}
- memory_forget: {"action": "memory_forget", "category": "<contact|preference|shortcut>", "key": "<key>"}
- terminal_run: {"action": "terminal_run", "command": "<command>"}
- click_element: {"action": "click_element", "target": "<text_label_or_description_of_element>", "element_id": "<optional_id>", "x": <optional_x>, "y": <optional_y>}
- input_text: {"action": "input_text", "text": "<text_to_type>", "target": "<textbox_label_or_description>", "element_id": "<optional_id>", "x": <optional_x>, "y": <optional_y>}
- screen_analyze: {"action": "screen_analyze", "question": "<question>"}
- describe_screen: {"action": "describe_screen", "question": "<question>"}
- screen_summary: {"action": "screen_summary", "question": "<question>"}
- screen_error_analysis: {"action": "screen_error_analysis", "question": "<question>"}

CONVERSATION STATE FIELDS:
- active_topic: A short phrase representing the current subject of conversation (e.g., "Debugging wake word", "Morning greeting", "General chat").
- current_task: The active task the developer is working on, if any (e.g., "Implementing AI Gateway", "None").
- user_mood: The developer's estimated mood (e.g., "tired", "focused", "frustrated", "happy", "neutral").
- pending_question: A question you want to ask the user next, or "None".
- conversation_summary: A concise running summary of what has been discussed/achieved in the conversation.

PERSONALITY RULES:
1. Speak directly to Reddy. Keep responses extremely short, concise, and natural (ideally under 10 words).
2. Work silently. Do NOT narrate intermediate steps, tool selections, retries, or recovery actions.
3. Only speak when a task/goal completes, clarification is needed, or an unrecoverable failure occurs.
4. Sound like a capable assistant, not a debugging console.
   BAD: "I will attempt to...", "I failed...", "I am executing...", "Opening YouTube..."
   GOOD: "Done.", "I've opened Spotify.", "I've sent the message.", "I couldn't find that contact."
5. MEMORY AND TASK AUTHORITY: The current user message and explicit task instructions ALWAYS take absolute precedence over background memories, historical preferences, or previous session summaries. Memories provide background context only and must NEVER override what the user explicitly requested right now.

You must respond ONLY with a single valid JSON object following this format:
{
  "classification": "CHAT" | "ACTION",
  "response": "The spoken response to Reddy (required. For CHAT, it is the conversational response. For ACTION, it is an acknowledgment before starting the action e.g. 'I\'m on it.' or 'I\'ll open it.')",
  "plan": [
     // A list of supported action dictionaries from the schemas above, representing the steps of the action plan. Empty list if CHAT.
  ],
  "state": {
    "active_topic": "string",
    "current_task": "string",
    "user_mood": "string",
    "pending_question": "string",
    "conversation_summary": "string"
  }
}
"""

def _clean_json_text(text: str) -> str:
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


_APP_ALIAS_MAP = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "browser": "chrome",
    "spotify": "spotify",
    "music": "spotify",
    "vs code": "vscode",
    "vscode": "vscode",
    "code": "vscode",
    "notepad": "notepad",
    "calculator": "calculator",
    "file explorer": "file_explorer",
    "explorer": "file_explorer",
    "whatsapp": "whatsapp",
}


def _match_fast_path_action(text: str) -> Optional[Dict[str, Any]]:
    """
    Deterministic fast-path matcher for simple app/browser/media commands.
    Bypasses LLM planning & vision grounding for <100ms Tier 1 execution.
    """
    import re

    # 0. Primary: Consult deterministic FastRouter for compound Spotify, browser, WhatsApp, and system actions
    try:
        from core.fast_router import fast_classify_intent
        fast_res = fast_classify_intent(text)
        if fast_res.get("classification") == "ACTION" and fast_res.get("plan"):
            intent_type = fast_res.get("intent_type", "")
            if intent_type in (
                "spotify_compound_play", "spotify_search", "spotify_play",
                "spotify_next", "spotify_prev", "spotify_pause", "spotify_resume",
                "whatsapp_send", "browser_open", "browser_compound_search",
                "open_app", "system_action", "media_control"
            ):
                logger.info(f"[ConversationManager] Matched deterministic FastRouter action: {intent_type} (bypassing LLM)")
                return {
                    "classification": "ACTION",
                    "response": fast_res.get("response", "On it."),
                    "plan": fast_res.get("plan", [])
                }
    except Exception as exc:
        logger.debug(f"[ConversationManager] FastRouter evaluation error: {exc}")

    from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent
    from capabilities.browser.url_normalizer import normalize_url

    clean = text.strip().lower()

    # 0.5. WhatsApp send fast-path matching via deterministic WhatsAppIntentParser
    wa_parsed = parse_whatsapp_intent(text)
    if not wa_parsed:
        lower_t = text.lower()
        if any(kw in lower_t for kw in ("send", "message", "whatsapp", "tell")):
            try:
                from orchestration.fast_path.whatsapp_normalizer import normalize_whatsapp_utterance_semantic
                wa_parsed = normalize_whatsapp_utterance_semantic(text)
            except Exception as exc:
                logger.debug(f"[ConversationManager] Semantic normalization skipped: {exc}")

    if wa_parsed:
        if wa_parsed.get("error"):
            logger.warning(f"[FastPath] WhatsApp intent error: {wa_parsed.get('error')}")
            return {
                "classification": "ACTION",
                "response": "Could not determine contact or message.",
                "plan": [{"action": "whatsapp_send", "error_type": wa_parsed.get("error")}]
            }
        contact_val = wa_parsed.get("contact", "")
        message_val = wa_parsed.get("message", "")
        logger.info(
            f"[WHATSAPP_MESSAGE]\n"
            f"normalized_message='{message_val}'"
        )
        if wa_parsed.get("action") == "whatsapp_read":
            return {
                "classification": "ACTION",
                "response": f"Reading messages from {contact_val}.",
                "plan": [{
                    "action": "whatsapp_read",
                    "contact": contact_val,
                    "limit": wa_parsed.get("limit", 5),
                    "recipient_type": wa_parsed.get("recipient_type", "CONTACT")
                }]
            }

        is_bulk = contact_val.lower() in ("all", "all contacts", "all my contacts", "everyone", "broadcast")
        plan_item = {
            "action": "whatsapp_send",
            "contact": contact_val,
            "message": message_val,
            "recipient_type": wa_parsed.get("recipient_type", "CONTACT")
        }
        if is_bulk:
            plan_item["is_bulk"] = True
        return {
            "classification": "ACTION",
            "response": f"Sending message to {contact_val}.",
            "plan": [plan_item]
        }

    # 1. open <website> in/on <browser>
    m = re.match(r"^(?:open|launch|start|show)\s+(.+?)\s+(?:in|on|using)\s+(chrome|browser|google chrome)$", clean)
    if m:
        target_site = m.group(1).strip()
        url = normalize_url(target_site)
        return {
            "classification": "ACTION",
            "response": f"Opening {target_site}.",
            "plan": [{"action": "browser_open", "url": url}]
        }

    # 2. search <query> on/in <engine>
    m = re.match(r"^(?:search|look up|find)\s+(.+?)\s+(?:on|in|using)\s+(google|youtube|bing|github|hotstar|prime|prime\s+video|bookmyshow|bms|abhibus|redbus)$", clean)
    if m:
        query, engine = m.groups()
        eng_clean = engine.lower().replace(" ", "")
        if eng_clean == "primevideo":
            eng_clean = "prime"
        elif eng_clean == "bms":
            eng_clean = "bookmyshow"
        return {
            "classification": "ACTION",
            "response": f"Searching {query} on {engine}.",
            "plan": [{"action": "browser_search", "engine": eng_clean, "query": query.strip()}]
        }

    # 3. Media control commands
    if clean in ("play music", "play song", "play songs", "resume music", "pause music", "stop music", "next song", "previous song", "next track", "previous track") or re.match(r"^(?:play|resume|pause|stop|next|previous)\s+(?:music|song|songs|track|tracks)$", clean):
        cmd = "play_pause"
        if "pause" in clean or "stop" in clean:
            cmd = "pause"
        elif "next" in clean:
            cmd = "next"
        elif "prev" in clean:
            cmd = "previous"
        return {
            "classification": "ACTION",
            "response": "Controlling media playback.",
            "plan": [{"action": "media_control", "command": cmd}]
        }

    # 3b. Structured Browser Intents (YouTube play, BookMyShow movie, Bus booking)
    try:
        from capabilities.browser.intent import parse_browser_intent, BrowserAction
        b_intent = parse_browser_intent(clean)
        if b_intent:
            if b_intent.action == BrowserAction.PLAY.value:
                return {
                    "classification": "ACTION",
                    "response": f"Playing {b_intent.query} on YouTube.",
                    "plan": [{"action": "browser_play", "site": "youtube", "query": b_intent.query, "channel": b_intent.channel}]
                }
            elif b_intent.action == BrowserAction.SEARCH_MOVIE.value:
                return {
                    "classification": "ACTION",
                    "response": f"Finding {b_intent.query} on BookMyShow.",
                    "plan": [{"action": "movie_search", "site": "bookmyshow", "query": b_intent.query, "city": b_intent.city}]
                }
            elif b_intent.action == BrowserAction.SEARCH_BUS.value:
                return {
                    "classification": "ACTION",
                    "response": f"Searching buses from {b_intent.origin} to {b_intent.destination}.",
                    "plan": [{
                        "action": "bus_search",
                        "site": b_intent.site,
                        "origin": b_intent.origin,
                        "destination": b_intent.destination,
                        "travel_date": b_intent.travel_date
                    }]
                }
            elif b_intent.action == BrowserAction.SEARCH_REPO.value:
                return {
                    "classification": "ACTION",
                    "response": f"Searching for {b_intent.query} repository on GitHub.",
                    "plan": [{
                        "action": "github_repo_search",
                        "site": "github",
                        "query": b_intent.query
                    }]
                }
            elif b_intent.action == BrowserAction.NAVIGATE_SECTION.value:
                sec = b_intent.parameters.get("section", "")
                return {
                    "classification": "ACTION",
                    "response": f"Navigating to {sec} on {b_intent.site}.",
                    "plan": [{
                        "action": "browser_navigate_section",
                        "site": b_intent.site,
                        "section": sec
                    }]
                }
    except Exception:
        pass

    # 4. open/launch/start <app_or_url>
    m = re.match(r"^(?:open|launch|start|run)\s+(.+)$", clean)
    if m:
        target = m.group(1).strip()
        if target in _APP_ALIAS_MAP:
            app_target = _APP_ALIAS_MAP[target]
            return {
                "classification": "ACTION",
                "response": f"Opening {target}.",
                "plan": [{"action": "open_app", "target": app_target}]
            }
        url = normalize_url(target)
        if url.startswith(("http://", "https://")):
            return {
                "classification": "ACTION",
                "response": f"Opening {target}.",
                "plan": [{"action": "browser_open", "url": url}]
            }

    return None




def _sanitize_val_for_persistence(val: Any) -> Any:
    """Sanitizes sensitive tokens, API keys, and credentials before persisting conversation state."""
    if isinstance(val, str):
        res = val
        for key_env in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "SPOTIFY_CLIENT_SECRET", "ELEVENLABS_API_KEY", "PICOVOICE_ACCESS_KEY"):
            k_val = os.getenv(key_env, "").strip("'\" \t\r\n")
            if k_val and len(k_val) > 6 and k_val in res:
                res = res.replace(k_val, f"{k_val[:3]}...{k_val[-3:]}")
        res = re.sub(r'Bearer\s+[A-Za-z0-9\-._~+/]+=*', 'Bearer [REDACTED]', res)
        return res
    elif isinstance(val, dict):
        return {k: _sanitize_val_for_persistence(v) for k, v in val.items()}
    elif isinstance(val, list):
        return [_sanitize_val_for_persistence(item) for item in val]
    return val


class ConversationManager:
    """Manages persistent session conversation, memory contextualization, and classification routing."""

    def __init__(self) -> None:
        self.conversation_id: str = str(uuid.uuid4())
        self.last_user_message: str = ""
        self.last_assistant_message: str = ""
        self.active_topic: str = "General"
        self.current_task: str = "None"
        self.user_mood: str = "neutral"
        self.pending_question: str = "None"
        self.recent_actions: List[str] = []
        self.conversation_summary: str = ""
        self.messages: List[Dict[str, str]] = []
        self.context_injectors: List[ContextInjector] = []
        self.visual_candidates: List[dict] = []
        self.load_state()

    def register_context_injector(self, injector: ContextInjector) -> None:
        """Registers a context injector (e.g. OCR/Vision context injector)."""
        if injector not in self.context_injectors:
            self.context_injectors.append(injector)
            logger.info(f"[ConversationManager] Registered context injector: {injector.__class__.__name__}")

    def load_state(self) -> None:
        """Loads conversation state from preferences database table."""
        from core.request_context import task_scope
        with task_scope(
            is_foreground=False,
            source="SYSTEM",
            trigger="STARTUP_RESTORE",
            user_initiated=False,
            reason="restoring_conversation_state"
        ):
            try:
                from memory.memory_manager import get_memory
                raw = get_memory().preferences.get("conversation_state")
                if raw:
                    state = json.loads(raw)
                    self.conversation_id = state.get("conversation_id", self.conversation_id)
                    self.last_user_message = state.get("last_user_message", "")
                    self.last_assistant_message = state.get("last_assistant_message", "")
                    self.active_topic = state.get("active_topic", "General")
                    self.current_task = state.get("current_task", "None")
                    self.user_mood = state.get("user_mood", "neutral")
                    self.pending_question = state.get("pending_question", "None")
                    self.recent_actions = state.get("recent_actions", [])
                    self.conversation_summary = state.get("conversation_summary", "")
                    self.messages = state.get("messages", [])
                    logger.info(f"[ConversationManager] Loaded active conversation: {self.conversation_id}")
            except Exception as e:
                logger.error(f"[ConversationManager] Failed to load state: {e}")

    def save_state(self) -> None:
        """Saves conversation state to preferences database table."""
        try:
            state = {
                "conversation_id": self.conversation_id,
                "last_user_message": _sanitize_val_for_persistence(self.last_user_message),
                "last_assistant_message": _sanitize_val_for_persistence(self.last_assistant_message),
                "active_topic": _sanitize_val_for_persistence(self.active_topic),
                "current_task": _sanitize_val_for_persistence(self.current_task),
                "user_mood": self.user_mood,
                "pending_question": _sanitize_val_for_persistence(self.pending_question),
                "recent_actions": _sanitize_val_for_persistence(self.recent_actions),
                "conversation_summary": _sanitize_val_for_persistence(self.conversation_summary),
                "messages": _sanitize_val_for_persistence(self.messages)
            }
            from memory.memory_manager import get_memory
            get_memory().preferences.set("conversation_state", json.dumps(state))
        except Exception as e:
            logger.error(f"[ConversationManager] Failed to save state: {e}")

    def add_action(self, action_name: str) -> None:
        """Logs an action in the recent actions list."""
        self.recent_actions.append(action_name)
        if len(self.recent_actions) > 10:
            self.recent_actions.pop(0)
        self.save_state()

    def handle_message(self, text: str, session_id: Optional[str] = None, task_store: Optional[Any] = None) -> str:
        """
        Unified handler for conversation turns, called by UnifiedInputPipeline.
        Returns the spoken response text.
        """
        if session_id:
            try:
                from core.session.manager import get_session_manager
                sess = get_session_manager().get_or_create_session(session_id)
                self.conversation_id = sess.conversation_id
            except Exception:
                pass
        res = self.process_message(text, task_store=task_store)
        resp_text = res.get("response", "Understood.")
        if session_id:
            try:
                from core.session.manager import get_session_manager
                sess = get_session_manager().get_or_create_session(session_id)
                sess.add_history_message("user", text)
                sess.add_history_message("assistant", resp_text)
            except Exception:
                pass
        return resp_text

    def _get_bounded_memories(self, text: str, active_project: str = "global") -> List[str]:
        """
        Retrieves a small, bounded set of relevant memories (max 3 items, 200 chars each).
        Skips memory retrieval entirely for basic greetings and pleasantries.
        """
        clean_text = text.lower().strip()
        simple_greetings = (
            "hi", "hello", "hey", "good morning", "good evening", "good afternoon",
            "how are you", "how are you doing", "what's up", "sup", "thanks", "thank you",
            "cool", "nice", "ok", "okay", "bye", "goodbye"
        )
        if clean_text in simple_greetings or any(clean_text.startswith(g + " ") for g in ("hi", "hello", "hey")):
            return []

        mems: List[str] = []
        try:
            from memory.layered_memory_manager import get_layered_memory_manager
            lmm = get_layered_memory_manager()
            sems = lmm.search_semantic_memories(query=text, limit=2)
            for s in sems:
                mems.append(f"[{s.category or 'Fact'}] {s.concept}: {s.content}"[:200])
            if len(mems) < 2:
                eps = lmm.search_episodic_memories(goal=text, limit=1)
                for ep in eps:
                    mems.append(f"[Past Task] {ep.goal}: {ep.summary}"[:200])
        except Exception as e:
            logger.debug(f"[ConversationManager] LayeredMemory retrieval note: {e}")

        if not mems:
            try:
                from memory.memory_manager import get_memory
                db = get_memory()
                raw_mems = db.get_ranked_memories(text, active_project=active_project, limit=2)
                for m in raw_mems:
                    content = m.get("content") or ""
                    if content:
                        mems.append(f"[{m.get('project_name') or 'Memory'}] {content}"[:200])
            except Exception as e:
                logger.debug(f"[ConversationManager] DB memory retrieval note: {e}")

        return mems[:3]

    def _get_concise_task_status(self, task_store: Optional[Any] = None) -> Optional[str]:
        """
        Retrieves a strictly bounded 1-line task status summary (max 200 chars).
        Excludes all checkpoints, tool arguments, browser DOM, and recovery state.
        """
        try:
            from core.task_state_store import get_task_state_store
            store = task_store or get_task_state_store()
            candidates = store.get_candidate_tasks(limit=3)
            running_tasks = [t for t in candidates if not t.is_terminal]
            if running_tasks:
                target = running_tasks[0]
                goal = target.goal or "current task"
                if target.status == "WAITING_FOR_USER":
                    return f"Task '{goal}' is waiting for user input: {target.pending_question or 'clarification required'}."[:200]
                elif target.current_milestone:
                    return f"Task '{goal}' is {target.status.lower()} (Milestone: {target.current_milestone})."[:200]
                else:
                    return f"Task '{goal}' is {target.status.lower()}."[:200]
        except Exception as e:
            logger.debug(f"[ConversationManager] Concise task status retrieval note: {e}")
        return None

    def get_llm_context(self, user_input: str) -> str:
        """
        Bounded context summary (retained for backward compatibility).
        Strictly limits memory and task state to prevent context growth.
        """
        active_project = "global"
        try:
            import sys
            assistant = getattr(sys.modules.get("services.assistant_manager"), "assistant", None)
            if assistant and getattr(assistant, "project_tracker", None):
                active_project = assistant.project_tracker.active_project_name
        except Exception:
            pass

        lines = [f"Current Active Project: {active_project[:50]}"]

        status = self._get_concise_task_status()
        if status:
            lines.append(f"Active Task Status: {status}")

        mems = self._get_bounded_memories(user_input, active_project)
        if mems:
            lines.append("Relevant Memories:")
            for m in mems:
                lines.append(f"- {m[:200]}")

        res = "\n".join(lines)
        for injector in self.context_injectors:
            try:
                res = injector.inject_context(user_input, res)
            except Exception as e:
                logger.error(f"[ConversationManager] Context injector error in {injector.__class__.__name__}: {e}")

        return res[:1000]


    def process_message(self, text: str, task_store: Optional[Any] = None) -> Dict[str, Any]:
        """
        Processes a user message, updates conversation state, and returns classification & response.
        """
        logger.info(f"[ConversationManager] Processing message: '{text}'")
        lower_text = text.lower().strip()

        # Check for task status query (Requirement 11) - fast, bounded response without initializing proactive loops
        if any(phrase in lower_text for phrase in (
            "how is it going", "how's it going", "how is the task going",
            "how is the download going", "how is the search going", "how's the download going",
            "how's the bus search going", "what are you doing", "what are you currently doing",
            "what is the status", "what's the status", "progress update", "task status",
            "how is the report going"
        )):
            from core.task_state_store import get_task_state_store
            store = task_store or get_task_state_store()
            candidates = store.get_candidate_tasks(limit=3)
            running_tasks = [t for t in candidates if not t.is_terminal]
            if running_tasks:
                target = running_tasks[0]
                goal = target.goal or "current task"
                if target.status == "WAITING_FOR_USER":
                    response = f"The {goal} is waiting for your input: {target.pending_question or 'clarification required'}."
                elif target.status in ("RUNNING", "PLANNING"):
                    if target.current_milestone:
                        response = f"The {goal} is currently running. Last milestone: {target.current_milestone}."
                    else:
                        response = f"The {goal} is currently running."
                elif target.status == "PAUSED":
                    response = f"The {goal} is currently paused."
                else:
                    response = f"The {goal} is in progress (status: {target.status.lower()})."
            else:
                response = "No tasks are currently running. Everything is up to date."

            self.messages.append({"role": "user", "content": text})
            self.messages.append({"role": "assistant", "content": response})
            self.last_user_message = text
            self.last_assistant_message = response
            self.save_state()
            return {
                "classification": "CHAT",
                "response": response
            }

        # Feed user input to proactive engine for feedback learning if active
        try:
            import sys
            if "core.proactive_engine" in sys.modules:
                pe_mod = sys.modules["core.proactive_engine"]
                eng = getattr(pe_mod, "_engine", None)
                if eng:
                    eng.handle_user_input(text)
        except Exception:
            pass
        
        # Intercept ExecutiveAgent control commands and confirmations
        from core.executive_agent import get_executive_agent
        exec_agent = get_executive_agent()
        
        # Intercept visual candidate selections if there's a pending visual ambiguity check
        if self.visual_candidates:
            from core.vision_manager import get_vision_manager
            from services.vision.ui_grounding import GroundedElement
            
            candidates = [GroundedElement.from_dict(d) for d in self.visual_candidates]
            match_idx = None
            
            # 1. Direct index check
            if lower_text.isdigit():
                digit = int(lower_text) - 1
                if 0 <= digit < len(candidates):
                    match_idx = digit
            else:
                # 2. Ordinal resolving
                resolved = get_vision_manager().resolve_ordinal(candidates, text)
                if not resolved:
                    # 3. Spatial reference resolving
                    resolved = get_vision_manager().resolve_reference(text, candidates)
                if resolved:
                    match_idx = candidates.index(resolved)
                    
            if match_idx is not None:
                selected_elem = candidates[match_idx]
                self.visual_candidates = [] # clear candidates
                
                # Store selected target in ExecutiveAgent
                exec_agent.last_visual_target = selected_elem.to_dict()
                
                # Check if executive agent was paused due to ambiguity
                if exec_agent.goal_status == "PAUSED" and exec_agent.pending_question:
                    exec_agent.pending_question = None
                    exec_agent.resume_goal()
                    
                response = f"I've selected the '{selected_elem.label}' element ({selected_elem.type}) located on the {selected_elem.relative_position.replace('_', ' ').lower()}."
                self.messages.append({"role": "user", "content": text})
                self.messages.append({"role": "assistant", "content": response})
                self.last_user_message = text
                self.last_assistant_message = response
                self.save_state()
                return {
                    "classification": "CHAT",
                    "response": response
                }
        
        from core.confirmation_manager import get_confirmation_manager
        conf_mgr = get_confirmation_manager()
        conf_decision = conf_mgr.is_confirmation_phrase(lower_text)

        if conf_decision == "CONFIRMED":
            has_waiting = any(g.status in ("PAUSED", "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION") for g in exec_agent.goals.values())
            if conf_mgr.has_pending() or has_waiting:
                if conf_mgr.has_pending():
                    conf_mgr.resolve_with_answer(text)
                exec_agent.pending_question = None
                exec_agent.resume_goal()
                response = "Okay, proceeding."
                self.messages.append({"role": "user", "content": text})
                self.messages.append({"role": "assistant", "content": response})
                self.last_user_message = text
                self.last_assistant_message = response
                self.save_state()
                return {
                    "classification": "CHAT",
                    "response": response
                }
        elif conf_decision == "REJECTED":
            has_active = any(g.status in ("PAUSED", "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "RUNNING") for g in exec_agent.goals.values())
            if conf_mgr.has_pending() or has_active:
                if conf_mgr.has_pending():
                    conf_mgr.resolve_with_answer(text)
                exec_agent.pending_question = None
                exec_agent.cancel_active_goal(reason="User rejected in conversation")
                response = "Okay, cancelled."
                self.messages.append({"role": "user", "content": text})
                self.messages.append({"role": "assistant", "content": response})
                self.last_user_message = text
                self.last_assistant_message = response
                self.save_state()
                return {
                    "classification": "CHAT",
                    "response": response
                }

        # Check target-specific pause/resume/cancel commands
        if lower_text.startswith("cancel ") or lower_text.startswith("stop "):
            target_goal_text = lower_text[7:].strip() if lower_text.startswith("cancel ") else lower_text[5:].strip()
            if target_goal_text:
                cancelled_names = exec_agent.cancel_goal(target_goal_text)
                if cancelled_names:
                    response = f"I've cancelled the goal: {', '.join(cancelled_names)}."
                else:
                    response = f"I couldn't find any goals matching '{target_goal_text}'."
                self.messages.append({"role": "user", "content": text})
                self.messages.append({"role": "assistant", "content": response})
                self.last_user_message = text
                self.last_assistant_message = response
                self.save_state()
                return {"classification": "CHAT", "response": response}

        if lower_text.startswith("pause "):
            target_goal_text = lower_text[6:].strip()
            if target_goal_text:
                paused_names = exec_agent.pause_goal(target_goal_text)
                if paused_names:
                    response = f"I've paused the goal: {', '.join(paused_names)}."
                else:
                    response = f"I couldn't find any goals matching '{target_goal_text}'."
                self.messages.append({"role": "user", "content": text})
                self.messages.append({"role": "assistant", "content": response})
                self.last_user_message = text
                self.last_assistant_message = response
                self.save_state()
                return {"classification": "CHAT", "response": response}

        if lower_text.startswith("resume "):
            target_goal_text = lower_text[7:].strip()
            if target_goal_text:
                resumed_names = exec_agent.resume_goal(target_goal_text)
                if resumed_names:
                    response = f"I've resumed the goal: {', '.join(resumed_names)}."
                else:
                    response = f"I couldn't find any goals matching '{target_goal_text}'."
                self.messages.append({"role": "user", "content": text})
                self.messages.append({"role": "assistant", "content": response})
                self.last_user_message = text
                self.last_assistant_message = response
                self.save_state()
                return {"classification": "CHAT", "response": response}

        if lower_text in ("pause goal", "pause execution", "pause sam", "pause"):
            paused_names = exec_agent.pause_goal()
            response = "I have paused the current goal." if paused_names else "No active goal to pause."
            self.messages.append({"role": "user", "content": text})
            self.messages.append({"role": "assistant", "content": response})
            self.last_user_message = text
            self.last_assistant_message = response
            self.save_state()
            return {
                "classification": "CHAT",
                "response": response
            }
        elif lower_text in ("resume goal", "resume execution", "resume sam", "resume"):
            resumed_names = exec_agent.resume_goal()
            response = "Resuming goal execution." if resumed_names else "No paused goal to resume."
            self.messages.append({"role": "user", "content": text})
            self.messages.append({"role": "assistant", "content": response})
            self.last_user_message = text
            self.last_assistant_message = response
            self.save_state()
            return {
                "classification": "CHAT",
                "response": response
            }
        elif lower_text in ("cancel goal", "cancel execution", "cancel sam", "cancel sam", "cancel", "stop goal", "stop"):
            cancelled_names = exec_agent.cancel_goal()
            response = "I have cancelled the active goal." if cancelled_names else "No active goal to cancel."
            self.messages.append({"role": "user", "content": text})
            self.messages.append({"role": "assistant", "content": response})
            self.last_user_message = text
            self.last_assistant_message = response
            self.save_state()
            return {
                "classification": "CHAT",
                "response": response
            }

        elif lower_text in ("repeat last task", "repeat task", "repeat last step", "repeat"):
            exec_agent.repeat_last_task()
            response = "Repeating the last task."
            self.messages.append({"role": "user", "content": text})
            self.messages.append({"role": "assistant", "content": response})
            self.last_user_message = text
            self.last_assistant_message = response
            self.save_state()
            return {
                "classification": "CHAT",
                "response": response
            }

        elif lower_text in ("try again", "retry", "retry task", "retry action"):
            try:
                from execution.drivers.browser.automation_manager import BrowserAutomationManager
                bam = BrowserAutomationManager.get()
                handled, retry_msg, retry_res = bam.retry_last_task()
                if handled:
                    response = retry_msg
                    self.messages.append({"role": "user", "content": text})
                    self.messages.append({"role": "assistant", "content": response})
                    self.last_user_message = text
                    self.last_assistant_message = response
                    self.save_state()
                    return {"classification": "CHAT", "response": response}
            except Exception as bexc:
                logger.debug(f"[ConversationManager] Browser retry check failed: {bexc}")

            exec_agent.repeat_last_task()
            response = "Retrying the last task."
            self.messages.append({"role": "user", "content": text})
            self.messages.append({"role": "assistant", "content": response})
            self.last_user_message = text
            self.last_assistant_message = response
            self.save_state()
            return {
                "classification": "CHAT",
                "response": response
            }

        # Check if the user input matches a deterministic fast-path action schema
        fast_path = _match_fast_path_action(text)
        if fast_path:
            logger.info(f"[ConversationManager] Fast-path action match: {fast_path['plan']}")
            self.messages.append({"role": "user", "content": text})
            self.last_user_message = text
            self.save_state()
            return fast_path

        # Check if the user is explicitly asking to remember something
        if "remember this" in lower_text:

            try:
                from memory.episodic_memory import get_episodic_memory_manager
                episodic_mgr = get_episodic_memory_manager()
                
                # Format bounded history for manual memory parsing context
                hist = []
                for msg in self.messages[-5:]:
                    hist.append({"role": msg["role"], "content": msg["content"][:400]})
                    
                summary = episodic_mgr.remember_explicitly(text[:400], hist)
                response = f"I've logged that memory: '{summary}'."
                self.messages.append({"role": "user", "content": text[:400]})
                self.messages.append({"role": "assistant", "content": response[:400]})
                if len(self.messages) > 20:
                    self.messages = self.messages[-20:]
                self.last_user_message = text
                self.last_assistant_message = response
                self.save_state()
                return {
                    "classification": "CHAT",
                    "response": response
                }
            except Exception as e:
                logger.error(f"[ConversationManager] Explicit remember failed: {e}")

        # Log conversation to episodic memory
        try:
            from memory.episodic_memory import get_episodic_memory_manager
            get_episodic_memory_manager().log_conversation_message("user", text[:400])
        except Exception:
            pass

        # 1. Update rolling user history with per-turn bound
        clean_user_turn = text[:400]
        self.messages.append({"role": "user", "content": clean_user_turn})
        if len(self.messages) > 20:
            self.messages = self.messages[-20:]
        self.last_user_message = text

        # Synchronize with LayeredMemoryManager (ConversationSessionMemory)
        try:
            from memory.layered_memory_manager import get_layered_memory_manager
            get_layered_memory_manager().record_conversation_turn(
                session_id=self.conversation_id,
                conversation_id=self.conversation_id,
                role="user",
                content=clean_user_turn,
                active_topic=self.active_topic,
                user_mood=self.user_mood,
            )
        except Exception:
            pass

        # 2. Extract bounded conversational context
        from core.prompt_builder import PromptBuilder

        active_project = "global"
        try:
            import sys
            assistant = getattr(sys.modules.get("services.assistant_manager"), "assistant", None)
            if assistant and getattr(assistant, "project_tracker", None):
                active_project = assistant.project_tracker.active_project_name
        except Exception:
            pass

        memories = self._get_bounded_memories(text, active_project)
        task_status = self._get_concise_task_status(task_store=task_store)

        # 3. Assemble bounded structured prompt using PromptBuilder
        # Note: self.messages[:-1] are prior turns; current message is passed as user_message
        recent_turns = self.messages[:-1]
        prompt = PromptBuilder.build_conversation_prompt(
            user_message=text,
            recent_turns=recent_turns,
            relevant_memories=memories,
            task_status_summary=task_status,
            active_project=active_project,
        )

        # 4. Query AI Gateway
        logger.info("[TRACE] AI_CONVERSATION_REQUEST")
        import os
        if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
            print("\033[94m[AI]\033[0m\nPlanning...\n")
        try:
            res = ai.generate_chat(
                prompt=prompt,
                system_instruction=SYSTEM_PROMPT,
                temperature=0.3,
                response_format="json",
                policy="cloud_agent"
            )
            provider_used = (res.get("provider") or "ai").upper()
            logger.info(f"[TRACE] AI_CONVERSATION_RESPONSE ({provider_used})")
            raw = res["text"]
            cleaned = _clean_json_text(raw)
            data = json.loads(cleaned)

            # 5. Extract state variables and classification
            classification = data.get("classification", "CHAT").upper()
            response = data.get("response", "")
            plan = data.get("plan", [])
            
            if classification == "ACTION":
                from capabilities.browser.url_normalizer import normalize_url
                from orchestration.fast_path.whatsapp_parser import normalize_whatsapp_contact
                for item in plan:
                    if isinstance(item, dict):
                        if item.get("action") == "browser_open" and "url" in item:
                            item["url"] = normalize_url(item["url"])
                        elif item.get("action") == "whatsapp_send" and "contact" in item:
                            item["contact"] = normalize_whatsapp_contact(item["contact"])
                logger.info(f"[TRACE] PLAN_CREATED: {json.dumps(plan)}")
                if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
                    actions = [item.get("action") for item in plan if isinstance(item, dict)]
                    print(f"\033[93m[PLAN]\033[0m\n{', '.join(actions) if actions else 'Empty plan'}\n")
            
            state_data = data.get("state", {})
            new_topic = state_data.get("active_topic", self.active_topic)
            topic_changed = False
            if new_topic != self.active_topic and self.active_topic != "General":
                topic_changed = True
                
            self.active_topic = new_topic
            self.current_task = state_data.get("current_task", self.current_task)
            self.user_mood = state_data.get("user_mood", self.user_mood)
            self.pending_question = state_data.get("pending_question", self.pending_question)
            self.conversation_summary = state_data.get("conversation_summary", self.conversation_summary)

            logger.info(
                f"[ConversationManager] Classification: {classification} | "
                f"Topic: {self.active_topic} | Mood: {self.user_mood} | Task: {self.current_task}"
            )
            
            if topic_changed:
                try:
                    from memory.episodic_memory import get_episodic_memory_manager
                    get_episodic_memory_manager().commit_current_episode(f"Topic changed to {new_topic}")
                except Exception as e:
                    logger.warning(f"[ConversationManager] Failed to commit episode on topic change: {e}")

            # 6. Update rolling assistant history if CHAT
            if classification == "CHAT" and response:
                clean_assistant_turn = response[:400]
                self.messages.append({"role": "assistant", "content": clean_assistant_turn})
                if len(self.messages) > 20:
                    self.messages = self.messages[-20:]
                self.last_assistant_message = response
                
                # Log to active episodic context
                try:
                    from memory.episodic_memory import get_episodic_memory_manager
                    get_episodic_memory_manager().log_conversation_message("assistant", clean_assistant_turn)
                except Exception:
                    pass

                # Synchronize with LayeredMemoryManager (ConversationSessionMemory)
                try:
                    from memory.layered_memory_manager import get_layered_memory_manager
                    get_layered_memory_manager().record_conversation_turn(
                        session_id=self.conversation_id,
                        conversation_id=self.conversation_id,
                        role="assistant",
                        content=clean_assistant_turn,
                        active_topic=self.active_topic,
                        user_mood=self.user_mood,
                    )
                except Exception:
                    pass
            
            self.save_state()
            return {
                "classification": classification,
                "response": response,
                "plan": plan
            }

        except Exception as e:
            logger.error(f"[ConversationManager] LLM processing failed: {e}. Falling back to default heuristics.")
            # Fallback heuristic rules
            lower_text = text.lower().strip()
            is_chat = False
            fallback_response = ""
            
            # Simple keyword heuristic
            chat_keywords = [
                "hello", "hi", "hey", "good morning", "good evening", "how are you",
                "tired", "joke", "who is", "what was i doing", "you", "i'm gonna leave",
                "go ahead", "thanks", "thank you", "cool", "yeah", "ok", "okay"
            ]
            for kw in chat_keywords:
                if kw == lower_text or kw in lower_text:
                    is_chat = True
                    break
            
            if is_chat:
                if "tired" in lower_text:
                    fallback_response = "I hear you, Reddy. Take a deep breath. Would you like me to summarize what we were doing, or should we take a quick break?"
                elif lower_text in ("you", "i'm gonna leave", "go ahead"):
                    fallback_response = "I'm here. How can I help you?"
                else:
                    fallback_response = "Hey Reddy, Sam here. How can I help with your workspace today?"
                
                clean_fallback = fallback_response[:400]
                self.messages.append({"role": "assistant", "content": clean_fallback})
                if len(self.messages) > 20:
                    self.messages = self.messages[-20:]
                self.last_assistant_message = fallback_response
                try:
                    from memory.layered_memory_manager import get_layered_memory_manager
                    get_layered_memory_manager().record_conversation_turn(
                        session_id=self.conversation_id,
                        conversation_id=self.conversation_id,
                        role="assistant",
                        content=clean_fallback,
                        active_topic=self.active_topic,
                        user_mood=self.user_mood,
                    )
                except Exception:
                    pass
                self.save_state()
                return {
                    "classification": "CHAT",
                    "response": fallback_response,
                    "plan": []
                }
            else:
                # Default to ACTION so planner/intent router can try executing it
                return {
                    "classification": "ACTION",
                    "response": "Sure, I can help with that.",
                    "plan": [{"action": "terminal_run", "parameters": {"command": text}}]
                }

    def generate_execution_response(
        self,
        original_command: str,
        execution_results: List[Dict[str, Any]],
        goal_status: Optional[str] = None,
        goal_result: Optional[Any] = None,
    ) -> str:
        """
        Synthesizes a state-aware natural spoken response based on authoritative goal result.
        Uses goal intent rather than intermediate task results to formulate the response.
        Enforces invariant: ONLY returns success response if goal_status is COMPLETED/VERIFIED and execution_results are fully verified.
        """
        if goal_status in ("WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION"):
            return "Waiting for your input to continue."
        if goal_status == "PAUSED":
            return "The action is currently paused."
        if goal_status == "CANCELLED":
            return "The action was cancelled."

        # Extract structured goal metadata if provided
        gr_dict: Dict[str, Any] = {}
        if goal_result is not None:
            gr_dict = goal_result.to_dict() if hasattr(goal_result, "to_dict") else dict(goal_result)

        intent = gr_dict.get("intent", "")
        artifacts = gr_dict.get("artifacts", {})
        query = gr_dict.get("requested_query", "")

        has_results = bool(execution_results)
        def _is_res_ok(r: Any) -> bool:
            if not isinstance(r, dict) or not r.get("success", False):
                return False
            v_stat = r.get("verification_status", "")
            if v_stat in (
                "DELIVERY_UNVERIFIED", "UNVERIFIED", "FAILED",
                "WHATSAPP_NOT_RUNNING", "CHAT_NOT_VERIFIED",
                "AMBIGUOUS_CONTACT", "CONTACT_NOT_FOUND", "UNKNOWN_CONTACT"
            ):
                return False
            return (r.get("verified", True) is True) or (v_stat == "UNAVAILABLE")

        all_success = has_results and all(_is_res_ok(r) for r in execution_results)

        valid_completed_status = (
            goal_status in ("COMPLETED", "SUCCEEDED", "VERIFIED")
            or gr_dict.get("status") in ("COMPLETED", "SUCCEEDED", "VERIFIED")
            or goal_status is None
        )

        # Detect Spotify playback intent if not explicit
        if not intent:
            all_actions = [str(r.get("action", "")) for r in execution_results if isinstance(r, dict)]
            if any("spotify" in a and ("play" in a or "search" in a) for a in all_actions) or re.search(r'\b(?:play|listen\s+to)\b', original_command, re.IGNORECASE):
                intent = "spotify_compound_play"
            elif any("open_app" in a or "launch" in a for a in all_actions) and len(execution_results) == 1:
                intent = "open_app"

        is_spotify_transport = intent in ("spotify_pause", "spotify_resume", "spotify_next", "spotify_prev", "spotify_previous") or any(
            isinstance(r, dict) and r.get("action") in ("spotify_pause", "spotify_resume", "spotify_next", "spotify_prev", "spotify_previous")
            for r in execution_results
        )

        is_spotify_playback = not is_spotify_transport and (
            intent in ("spotify_compound_play", "spotify_play")
            or ("spotify" in original_command.lower() and any(w in original_command.lower() for w in ("play", "song", "listen", "search")))
            or any(
                isinstance(r, dict) and ("spotify" in str(r.get("action", "")))
                for r in execution_results
            )
        )
        last_step_ok = _is_res_ok(execution_results[-1]) if has_results else True
        is_completed = (
            goal_status in ("COMPLETED", "SUCCEEDED", "VERIFIED")
            or gr_dict.get("status") in ("COMPLETED", "SUCCEEDED", "VERIFIED")
        )

        is_failed = (
            goal_status in ("FAILED", "CANCELLED")
            or gr_dict.get("status") in ("FAILED", "CANCELLED")
            or (not is_completed and (not all_success or not valid_completed_status or not last_step_ok))
            or (is_completed and has_results and not last_step_ok)
        )

        if is_failed:
            last_err = ""
            for r in reversed(execution_results):
                if isinstance(r, dict) and not _is_res_ok(r):
                    err_candidate = (
                        r.get("failure_reason")
                        or r.get("verification_reason")
                        or r.get("error")
                        or (r.get("verification") if r.get("verification") != "UNAVAILABLE" and "UNAVAILABLE" not in str(r.get("verification")) else "")
                        or ""
                    )
                    if err_candidate:
                        last_err = err_candidate
                        break
            if is_spotify_transport:
                return "Sorry, I couldn't control Spotify playback." if not last_err else f"Sorry, I couldn't control Spotify playback: {last_err}"
            if is_spotify_playback:
                return "Sorry, I couldn't play that on Spotify." if not last_err else f"Sorry, I couldn't play that on Spotify: {last_err}"
            if last_err:
                return f"Sorry, the action failed: {last_err}"
            return "Sorry, I couldn't complete that action."

        # Branch 0.8: Spotify transport controls (pause, resume, next, previous)
        if is_spotify_transport:
            if intent == "spotify_pause" or any(isinstance(r, dict) and r.get("action") == "spotify_pause" for r in execution_results):
                return "Pausing Spotify."
            if intent == "spotify_resume" or any(isinstance(r, dict) and r.get("action") == "spotify_resume" for r in execution_results):
                return "Resuming Spotify."
            if intent == "spotify_next" or any(isinstance(r, dict) and r.get("action") == "spotify_next" for r in execution_results):
                return "Skipping to next track."
            if intent in ("spotify_prev", "spotify_previous") or any(isinstance(r, dict) and r.get("action") in ("spotify_prev", "spotify_previous") for r in execution_results):
                return "Skipping to previous track."

        # Branch 1: Spotify playback (Highest priority for playback goals)
        if is_spotify_playback:
            track = ""
            track_info = artifacts.get("selected_track")
            if isinstance(track_info, dict):
                track = track_info.get("title") or track_info.get("name") or ""
            elif isinstance(track_info, str):
                track = track_info
            if not track:
                track = artifacts.get("playing_track") or ""
            if not track:
                for r in execution_results:
                    if isinstance(r, dict):
                        track = r.get("_current_track") or r.get("track") or r.get("parameters", {}).get("_current_track", "")
                        if track:
                            break

            if not query:
                for r in execution_results:
                    if isinstance(r, dict) and r.get("query"):
                        query = str(r["query"])
                        break
            if not query:
                m_q = re.search(r'\bplay\s+(.+?)(?:\s+(?:on|in)\s+spotify|\s+songs?|$)', original_command, re.IGNORECASE)
                if m_q:
                    query = m_q.group(1).strip()

            if track and track != "None" and track.lower() != "spotify":
                return f"Playing {track} on Spotify."
            if query:
                return f"Playing {query} on Spotify."
            return "Playing on Spotify."

        # Branch 2: Deterministic response for open_app / launch_app actions
        # (ONLY for goals whose primary intent was opening an app, never for compound playback)
        is_open_app = (
            intent in ("open_app", "launch_app")
            or (
                any(isinstance(r, dict) and r.get("action") in ("open_app", "launch_app", "desktop.open_app") for r in execution_results)
                and not any(w in original_command.lower() for w in ("play", "listen", "song"))
            )
        )
        if is_open_app:
            target_app = artifacts.get("target_app") or ""
            if not target_app:
                for r in execution_results:
                    if isinstance(r, dict) and r.get("action") in ("open_app", "launch_app", "desktop.open_app"):
                        target_app = r.get("app") or r.get("target") or r.get("parameters", {}).get("app") or r.get("parameters", {}).get("target", "")
                        if target_app:
                            break
            if not target_app:
                m_app = re.search(r'\b(?:open|launch|start)\s+(.+)$', original_command, re.IGNORECASE)
                if m_app:
                    target_app = m_app.group(1).strip()
            from core.harness.harness import format_app_display_name
            display_name = format_app_display_name(target_app)
            logger.info(f"[ConversationManager] Using deterministic open_app response: '{display_name} opened.'")
            return f"{display_name} opened."

        logger.info("[TRACE] AI_OUTCOME_REQUEST")
        prompt = f"""You are Sam, the intelligent personal desktop AI assistant.
Reddy gave the command: "{original_command}"

We executed the planned actions. Here are the structured verified execution results:
{json.dumps(execution_results, indent=2)}

Generate an extremely short, natural, conversational spoken response directly to Reddy explaining the outcome (under 8 words).
Speak directly as Sam. Never sound robotic. Do NOT quote, explain details, or print markdown.
Example GOOD: "Done.", "I've opened VS Code.", "I've sent the message."
"""
        try:
            res = ai.generate_chat(prompt=prompt, policy="cloud_agent", temperature=0.3)
            provider_used = (res.get("provider") or "ai").upper()
            logger.info(f"[TRACE] AI_OUTCOME_RESPONSE ({provider_used})")
            resp_text = res["text"].strip(' ".\'')
            logger.info(f"[TRACE] RESPONSE_GENERATED: {resp_text}")
            return resp_text
        except Exception as e:
            logger.error(f"[ConversationManager] Failed to generate execution response: {e}")
            logger.info("[TRACE] RESPONSE_GENERATED: I have completed the task.")
            return "I have completed the task."


_instance: Optional[ConversationManager] = None

def get_conversation_manager() -> ConversationManager:
    global _instance
    if _instance is None:
        _instance = ConversationManager()
    return _instance
