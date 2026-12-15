import contextlib
import contextvars
import json
import os
import re
import time
import threading
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List, Iterator
from urllib.parse import urlparse
from logs.logger import logger


_ACTIVE_PROJECT_RESOLVER = None
_ACTIVE_PROJECT_LOCK = threading.Lock()
_SCOPED_ACTIVE_PROJECT_RESOLVER: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar(
    "sam_scoped_active_project_resolver",
    default=None,
)


def register_active_project_resolver(fn) -> None:
    """Registers an optional callback returning the active project name without importing services/."""
    global _ACTIVE_PROJECT_RESOLVER
    with _ACTIVE_PROJECT_LOCK:
        _ACTIVE_PROJECT_RESOLVER = fn


@contextlib.contextmanager
def active_project_resolver_scope(fn) -> Iterator[None]:
    """Bind a runtime-scoped active-project resolver via ContextVar."""
    token = _SCOPED_ACTIVE_PROJECT_RESOLVER.set(fn)
    try:
        yield
    finally:
        _SCOPED_ACTIVE_PROJECT_RESOLVER.reset(token)


def _resolve_active_project() -> str:
    resolver = _SCOPED_ACTIVE_PROJECT_RESOLVER.get()
    if resolver is None:
        with _ACTIVE_PROJECT_LOCK:
            resolver = _ACTIVE_PROJECT_RESOLVER
    if callable(resolver):
        try:
            val = resolver()
            if val:
                return str(val)
        except Exception:
            pass
    return "global"


def _strip_code_fences(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2:
            if lines[-1].strip().startswith("```"):
                return "\n".join(lines[1:-1]).strip()
            return "\n".join(lines[1:]).strip()
    return text


_PRIVATE_MEMORY_PATTERNS = (
    re.compile(r"\b(?:my\s+(?:preferred|favorite|favourite|default)\s+[a-z0-9_ ]+|prefer(?:red)?\s+[a-z0-9_ ]+\s+preference)\b", re.IGNORECASE),
    re.compile(r"\b(?:actually[,\s]+i\s+prefer|i\s+prefer\s+|remember\s+(?:that\s+)?my\s+|forget\s+my\s+|change\s+my\s+preferred\s+|update\s+my\s+preferred\s+|switch\s+my\s+(?:preferred|coding)\s+)\b", re.IGNORECASE),
    re.compile(r"\b(?:updated\s+your\s+.+?\s+preference|your\s+(?:preferred|favorite)\s+.+?\s+is\b|which\s+(?:preference|exact\s+.+?\s+value)\b|preference\s+phrase\s+was\s+(?:incomplete|ambiguous))", re.IGNORECASE),
    re.compile(r"\bpreference\.[a-z0-9_]+\b", re.IGNORECASE),
    re.compile(r"\[MEMORY_CLARIFICATION_PROMPT\]|\[PRIVATE_MEMORY_TURN_REDACTED\]"),
)


def _contains_private_memory_or_secret(text: str) -> bool:
    """Detects private user preferences, memory clarifications, or credentials that must stay local."""
    if not text or not isinstance(text, str):
        return False
    try:
        from memory.policy.memory_policy import MemoryPolicy  # noqa: PLC0415
        _, has_sec = MemoryPolicy().sanitize(text)
        if has_sec:
            return True
    except Exception:
        pass
    for pat in _PRIVATE_MEMORY_PATTERNS:
        if pat.search(text):
            return True
    return False


def _sanitize_text(text: str) -> str:
    """Sanitizes API keys, Bearer tokens, and secrets from episodic text before recording."""
    if not text or not isinstance(text, str):
        return ""
    res = text
    try:
        from memory.policy.memory_policy import MemoryPolicy  # noqa: PLC0415
        res, _ = MemoryPolicy().sanitize(res)
    except Exception:
        pass
    for key_env in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "SPOTIFY_CLIENT_SECRET", "ELEVENLABS_API_KEY", "PICOVOICE_ACCESS_KEY"):
        k_val = os.getenv(key_env, "").strip("'\" \t\r\n")
        if k_val and len(k_val) > 6 and k_val in res:
            res = res.replace(k_val, f"{k_val[:3]}...{k_val[-3:]}")
    res = re.sub(r'Bearer\s+[A-Za-z0-9\-._~+/]+=*', 'Bearer [REDACTED]', res)
    return res


def _summarize_with_gateway(prompt: str) -> str:
    if _contains_private_memory_or_secret(prompt):
        logger.info("[EpisodicMemory] Blocked background cloud LLM egress for private memory/preference or secret content (local-only policy).")
        return ""
    from core.request_context import set_is_foreground
    set_is_foreground(False)
    from providers.llm.gateway import generate_chat
    res = generate_chat(
        prompt=prompt,
        temperature=0.2,
        source="BACKGROUND",
        trigger="BACKGROUND_MEMORY",
        user_initiated=False,
        reason="episodic_memory_summarization",
    )
    return str(res.get("text") or "") if isinstance(res, dict) else str(res or "")

def cosine_similarity(a: List[float], b: List[float]) -> float:
    """Calculate the cosine similarity between two numeric vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(x * x for x in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)

def _extract_domain(url: str) -> str:
    """Extract clean domain name from a URL."""
    if not url or url == "None":
        return ""
    try:
        parsed = urlparse(url)
        netloc = parsed.netloc
        if not netloc and parsed.path:
            netloc = urlparse("http://" + url).netloc
        return netloc.lower().replace("www.", "")
    except Exception:
        return url


def safe_parse_json_dict(text: Any) -> Optional[Dict[str, Any]]:
    """
    Safely parses model output into a dictionary, handling:
    - empty string / None / whitespace
    - markdown-wrapped JSON (```json ... ```)
    - leading/trailing non-JSON commentary
    - malformed JSON or provider errors
    Never raises an exception.
    """
    if not text or not isinstance(text, str):
        return None

    cleaned = text.strip()
    if not cleaned:
        return None

    # 1. Strip markdown fences if present
    cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\s*```$', '', cleaned)
    cleaned = cleaned.strip()

    # 2. Direct json.loads
    try:
        val = json.loads(cleaned)
        if isinstance(val, dict):
            return val
    except Exception:
        pass

    # 3. Search for outermost JSON object {...}
    m = re.search(r'(\{[\s\S]*\})', cleaned)
    if m:
        try:
            val = json.loads(m.group(1))
            if isinstance(val, dict):
                return val
        except Exception:
            pass

    return None

class EpisodeState:
    """In-memory representation of the active episodic window."""
    def __init__(self) -> None:
        self.start_time: float = time.time()
        self.foreground_app: str = "unknown"
        self.window_title: str = ""
        self.browser_url: str = ""
        self.workspace: str = ""
        self.active_file: str = ""
        
        self.apps_used: set[str] = set()
        self.urls_visited: set[str] = set()
        self.people_mentioned: set[str] = set()
        self.topics_discussed: set[str] = set()
        self.commands_run: List[Dict[str, Any]] = []
        self.conversations: List[Dict[str, str]] = []
        self.contains_private_content: bool = False

_EPISODIC_EXECUTOR = None
_EPISODIC_EXEC_LOCK = threading.Lock()
_BACKGROUND_SHUTTING_DOWN = threading.Event()
_BACKGROUND_GEN: int = 0
_IN_FLIGHT_FUTURES: set = set()
_BG_CTX = threading.local()


def allow_episodic_background() -> int:
    """Re-enables episodic background commits cleanly when starting a fresh runtime."""
    global _BACKGROUND_GEN
    with _EPISODIC_EXEC_LOCK:
        _BACKGROUND_SHUTTING_DOWN.clear()
        return _BACKGROUND_GEN


def _current_bg_gen() -> Optional[int]:
    return getattr(_BG_CTX, "gen", None)


def is_episodic_shutting_down(expected_gen: Optional[int] = None) -> bool:
    """Returns True if shutdown has begun or the background generation was superseded."""
    if _BACKGROUND_SHUTTING_DOWN.is_set():
        return True
    if expected_gen is not None and _BACKGROUND_GEN != expected_gen:
        return True
    return False


def shutdown_episodic_background(timeout_sec: float = 2.5) -> Dict[str, Any]:
    """Stops accepting new episodic background tasks, cancels queued ones, and bounds wait for active ones.

    Note: Python's Future.cancel() cancels only queued (not yet started) tasks; already-running
    inference threads are awaited up to ``timeout_sec`` and any late results are discarded before
    embedding generation or SQLite insertion via ``_BACKGROUND_GEN`` and ``_BACKGROUND_SHUTTING_DOWN``.
    """
    global _EPISODIC_EXECUTOR, _BACKGROUND_GEN
    from concurrent.futures import wait as _wait_futures  # noqa: PLC0415

    with _EPISODIC_EXEC_LOCK:
        _BACKGROUND_SHUTTING_DOWN.set()
        _BACKGROUND_GEN += 1
        current_gen = _BACKGROUND_GEN
        executor = _EPISODIC_EXECUTOR
        _EPISODIC_EXECUTOR = None
        futures = [f for f in _IN_FLIGHT_FUTURES if not f.done()]

    cancelled_queued = 0
    running_futures = []
    for fut in futures:
        if fut.cancel():
            cancelled_queued += 1
        elif not fut.done():
            running_futures.append(fut)

    settled_in_flight = 0
    timed_out_in_flight = 0
    if running_futures:
        done, not_done = _wait_futures(running_futures, timeout=max(0.0, float(timeout_sec)))
        settled_in_flight = len(done)
        timed_out_in_flight = len(not_done)

    if executor is not None:
        try:
            executor.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            logger.debug(f"[EpisodicMemory] Executor shutdown notice: {exc}")

    stats = {
        "shutting_down": True,
        "generation": current_gen,
        "cancelled_queued": cancelled_queued,
        "settled_in_flight": settled_in_flight,
        "timed_out_in_flight": timed_out_in_flight,
    }
    logger.info(f"[EpisodicMemory] Background shutdown complete: {stats}")
    return stats


def _submit_episodic_background(fn, *args):
    """Submits episodic maintenance to a single bounded background worker unless shutting down."""
    global _EPISODIC_EXECUTOR
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    with _EPISODIC_EXEC_LOCK:
        if _BACKGROUND_SHUTTING_DOWN.is_set():
            logger.debug("[EpisodicMemory] Rejecting background commit submission during shutdown.")
            return None
        if _EPISODIC_EXECUTOR is None:
            _EPISODIC_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="episodic_bg")
        submit_gen = _BACKGROUND_GEN

        def _guarded_runner() -> None:
            if is_episodic_shutting_down(submit_gen):
                return
            _BG_CTX.gen = submit_gen
            try:
                fn(*args)
            finally:
                _BG_CTX.gen = None

        fut = _EPISODIC_EXECUTOR.submit(_guarded_runner)
        _IN_FLIGHT_FUTURES.add(fut)
        fut.add_done_callback(lambda done_fut: _IN_FLIGHT_FUTURES.discard(done_fut))
        return fut


class EpisodicMemoryManager:
    """Subsystem managing human-like episodic memories, semantic vector retrieval, and daily digests."""
    def __init__(self) -> None:
        from memory.memory_manager import get_memory
        self._db = get_memory()._db
        self.current_episode = EpisodeState()
        self._lock = threading.Lock()

    def handle_context_changed(self, new_context: Dict[str, Any]) -> None:
        """Processes desktop context updates and triggers memory commits on activity transitions."""
        with self._lock:
            app = new_context.get("foreground_app", "unknown")
            title = _sanitize_text(new_context.get("window_title", ""))
            url = _sanitize_text(new_context.get("browser_url", "None"))
            workspace = new_context.get("workspace", "None")
            active_file = _sanitize_text(new_context.get("active_file", "None"))
            if (
                _contains_private_memory_or_secret(title)
                or _contains_private_memory_or_secret(url)
                or _contains_private_memory_or_secret(active_file)
            ):
                self.current_episode.contains_private_content = True
            
            if self.current_episode.foreground_app == "unknown":
                self.current_episode.foreground_app = app
                self.current_episode.window_title = title
                self.current_episode.browser_url = url
                self.current_episode.workspace = workspace
                self.current_episode.active_file = active_file
                
            if app and app != "unknown":
                self.current_episode.apps_used.add(app)
            if url and url != "None":
                domain = _extract_domain(url)
                if domain:
                    self.current_episode.urls_visited.add(domain)
                    
            prev_app = self.current_episode.foreground_app
            if app != prev_app:
                duration = time.time() - self.current_episode.start_time
                
                # Triggers
                is_prev_coding = "code" in prev_app.lower()
                is_curr_coding = "code" in app.lower()
                
                browsers = ["chrome", "msedge", "firefox", "brave"]
                is_prev_browser = any(b in prev_app.lower() for b in browsers)
                is_curr_browser = any(b in app.lower() for b in browsers)
                
                should_commit = False
                reason = ""
                
                if is_prev_coding and not is_curr_coding:
                    should_commit = True
                    reason = "Coding session ended"
                elif is_prev_browser and not is_curr_browser:
                    should_commit = True
                    reason = "Browser research session ended"
                elif duration >= 60.0:
                    should_commit = True
                    reason = f"Application changed from {prev_app} to {app}"
                    
                if should_commit:
                    episode_to_commit = self.current_episode
                    self.current_episode = EpisodeState()
                    self.current_episode.foreground_app = app
                    self.current_episode.window_title = title
                    self.current_episode.browser_url = url
                    self.current_episode.workspace = workspace
                    self.current_episode.active_file = active_file

                    _submit_episodic_background(self._commit_episode_in_background, episode_to_commit, reason)
                else:
                    self.current_episode.foreground_app = app
                    self.current_episode.window_title = title
                    self.current_episode.browser_url = url
                    self.current_episode.workspace = workspace
                    self.current_episode.active_file = active_file

    def log_command(self, command: str, action: str, result: str) -> None:
        """Logs an action executed by the assistant to the current episode."""
        clean_command = _sanitize_text(command)
        res_lower = str(result or "").strip().lower()
        # Prevent failed/unverified tool executions from polluting reusable workflow episodes
        if any(tok in res_lower for tok in ("failed", "error", "unverified", "outcome_unknown", "denied")):
            logger.debug(f"[EpisodicMemory] Ignoring failed/unverified action log for episode memory: {action}")
            return
        with self._lock:
            self.current_episode.commands_run.append({
                "command": clean_command,
                "action": action,
                "result": result,
                "timestamp": datetime.now().strftime("%H:%M:%S")
            })

    def log_conversation_message(self, role: str, content: str) -> None:
        """Logs non-private chat interactions to the current episode; marks & redacts private preference/memory turns."""
        raw_content = str(content or "")
        clean_content = _sanitize_text(raw_content)
        is_private = _contains_private_memory_or_secret(raw_content) or _contains_private_memory_or_secret(clean_content)
        with self._lock:
            if is_private:
                self.current_episode.contains_private_content = True
                self.current_episode.conversations.append({
                    "role": role,
                    "content": "[PRIVATE_MEMORY_TURN_REDACTED]",
                })
                return
            self.current_episode.conversations.append({
                "role": role,
                "content": clean_content
            })
            
            # Simple heuristic to extract mentioned contacts/people
            try:
                from memory.memory_manager import get_memory
                contacts = get_memory().contacts.all()
                for c in contacts:
                    name = c.get("name", "")
                    if name and name.lower() in clean_content.lower():
                        self.current_episode.people_mentioned.add(name)
            except Exception:
                pass

    def commit_current_episode(self, reason: str, synchronous: bool = False) -> None:
        """Explicitly commits the current episodic context (e.g. on shutdown or topic change)."""
        with self._lock:
            episode_to_commit = self.current_episode
            self.current_episode = EpisodeState()
            
        if synchronous:
            self._commit_episode_in_background(episode_to_commit, reason)
        else:
            _submit_episodic_background(self._commit_episode_in_background, episode_to_commit, reason)

    def _commit_episode_in_background(self, episode: EpisodeState, reason: str) -> None:
        import os as _os  # noqa: PLC0415
        bg_gen = _current_bg_gen()
        if is_episodic_shutting_down(bg_gen):
            logger.debug("[EpisodicMemory] Dropping queued background commit due to shutdown.")
            return
        if _os.environ.get("SAM_DISABLE_BACKGROUND_EPISODIC_LLM", "").strip().lower() in ("1", "true", "yes"):
            return
        from core.request_context import set_is_foreground
        set_is_foreground(False)
        duration = time.time() - episode.start_time
        if not episode.commands_run and not episode.conversations:
            # Avoid external LLM inference for brief/incidental desktop or browser tab switches
            if duration < 60.0 or (len(episode.apps_used) <= 2 and duration < 180.0):
                logger.debug(f"[EpisodicMemory] Skipping incidental activity episode ({duration:.1f}s, apps={len(episode.apps_used)}).")
                return
        self._create_memory_from_episode(episode, duration, reason)

    def _create_memory_from_episode(self, episode: EpisodeState, duration: float, reason: str) -> None:
        bg_gen = _current_bg_gen()
        if bg_gen is not None and is_episodic_shutting_down(bg_gen):
            logger.debug("[EpisodicMemory] Skipping episode summarization before call due to shutdown.")
            return
        commands_str = ""
        for cmd in episode.commands_run[-10:]:
            commands_str += f"- [{cmd.get('timestamp')}] Command: '{cmd.get('command')}', Action: '{cmd.get('action')}', Result: '{cmd.get('result')}'\n"

        conv_str = ""
        for msg in episode.conversations[-10:]:
            conv_str += f"{msg['role'].capitalize()}: {msg['content']}\n"

        active_project = _resolve_active_project()

        if (
            getattr(episode, "contains_private_content", False)
            or _contains_private_memory_or_secret(commands_str)
            or _contains_private_memory_or_secret(conv_str)
            or _contains_private_memory_or_secret(episode.window_title)
            or _contains_private_memory_or_secret(episode.active_file)
            or _contains_private_memory_or_secret(active_project)
            or any(_contains_private_memory_or_secret(u) for u in (episode.urls_visited or ()))
            or any(_contains_private_memory_or_secret(t) for t in (episode.topics_discussed or ()))
            or any(_contains_private_memory_or_secret(a) for a in (episode.apps_used or ()))
        ):
            logger.info("[EpisodicMemory] Local-only privacy boundary blocked cloud summarization/embedding for private episode.")
            return

        prompt = f"""You are the Episodic Memory Manager for sam, a desktop AI assistant.
Analyze the following user activities from a recent episode of interaction to determine if it's a meaningful experience to store, and summarize it:

Reason for ending episode: {reason}
Duration: {duration:.1f} seconds
Active Project: {active_project}
Applications used: {list(episode.apps_used)}
Websites/URLs visited: {list(episode.urls_visited)}
People mentioned: {list(episode.people_mentioned)}
Topics discussed: {list(episode.topics_discussed)}
Commands executed:
{commands_str or 'None'}
Conversation messages:
{conv_str or 'None'}

Your task is to:
1. Determine if this episode represents a meaningful experience/event in the user's day (e.g. coding a feature, researching a topic, listening to music while working, discussing an architectural design, etc.).
   If it is just noise (e.g. brief accidental window switching, idle time, or no real task or interaction took place), set "meaningful" to false.
2. If it is meaningful, summarize it into a natural, human-like episodic memory (e.g. "Worked on sam AI Assistant", "Watched YouTube tutorials about AI agents", "Played Spotify while coding").
3. Determine the importance of this event (1 to 10 scale).
4. Estimate Reddy's emotion (e.g., focused, happy, frustrated, neutral).
5. Identify any follow-up tasks or next steps discussed or implied.

Respond ONLY with a valid JSON object in the following format:
{{
  "meaningful": true,
  "summary": "Worked on sam AI Assistant memory module",
  "people": ["Reddy"],
  "applications": ["VS Code", "Chrome"],
  "project": "sam AI Assistant",
  "websites": ["github.com"],
  "topic": "Episodic Memory",
  "importance": 7,
  "emotion": "focused",
  "follow_up": "Implement semantic retrieval using embeddings"
}}
"""
        try:
            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                logger.debug("[EpisodicMemory] Aborting summarization before gateway call due to shutdown.")
                return
            raw_res = _summarize_with_gateway(prompt)
            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                logger.info("[EpisodicMemory] Discarding late episodic summary after shutdown.")
                return
            res = safe_parse_json_dict(raw_res)
            
            if not res:
                logger.info("[EpisodicMemory] Non-JSON or empty response from model. Skipping episodic memory gracefully.")
                return
            
            if not res.get("meaningful", False):
                logger.info(f"[EpisodicMemory] Episode not meaningful enough: {res.get('summary', 'No summary')}")
                return
                
            summary = res.get("summary", "")
            if not summary:
                return
                
            people = json.dumps(res.get("people", []))
            applications = json.dumps(res.get("applications", list(episode.apps_used)))
            project = res.get("project", active_project)
            websites = json.dumps(res.get("websites", list(episode.urls_visited)))
            topic = str(res.get("topic") or "")
            importance = int(res.get("importance") or 5)
            emotion = str(res.get("emotion") or "neutral")
            follow_up = str(res.get("follow_up") or "")
            
            text_to_embed = f"Summary: {summary}. Topic: {topic}. Project: {project}."
            if res.get("people"):
                text_to_embed += f" People: {', '.join(res.get('people'))}."
            if res.get("applications"):
                text_to_embed += f" Applications: {', '.join(res.get('applications'))}."

            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                logger.info("[EpisodicMemory] Skipping embedding and DB insert after shutdown.")
                return
                
            from providers.llm.gateway import generate_embeddings
            embed_res = generate_embeddings(text_to_embed)
            embedding = json.dumps(embed_res.get("embedding", []))
            
            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                logger.info("[EpisodicMemory] Skipping late DB insert after shutdown.")
                return

            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding)
                )
            logger.info(f"[EpisodicMemory] Created new memory: '{summary}'")
        except Exception as e:
            if is_episodic_shutting_down(bg_gen):
                logger.debug(f"[EpisodicMemory] Late background task terminated during shutdown: {e}")
                return
            logger.error(f"[EpisodicMemory] Failed to create episodic memory: {e}")

    def remember_explicitly(self, text: str, conversation_history: List[Dict[str, str]]) -> str:
        """Saves a high-priority manual memory from a 'remember this' user command."""
        conv_str = ""
        for msg in conversation_history[-10:]:
            conv_str += f"{msg['role'].capitalize()}: {msg['content']}\n"
            
        active_project = _resolve_active_project()

        prompt = f"""You are the Episodic Memory Manager for sam.
The user explicitly asked to remember something. Analyze the user text and conversation context to extract the precise fact/memory:

User instruction: {text}
Active Project: {active_project}
Recent Conversation:
{conv_str}

Please extract the memory details and return them in JSON format.
Set importance to a high value (8 or 9) since this was explicitly requested.

Respond ONLY with a valid JSON object in the following format:
{{
  "summary": "Reddy prefers working on the visual module on Sundays",
  "people": ["Reddy"],
  "applications": [],
  "project": "sam AI Assistant",
  "websites": [],
  "topic": "Preferences",
  "importance": 9,
  "emotion": "focused",
  "follow_up": ""
}}
"""
        try:
            bg_gen = _current_bg_gen()
            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                return ""
            is_private_explicit = (
                _contains_private_memory_or_secret(text)
                or _contains_private_memory_or_secret(conv_str)
            )
            if is_private_explicit:
                safe_summary = _sanitize_text(text).replace("remember this", "").strip(" :") or "Private memory item"
                logger.info("[EpisodicMemory] Local-only privacy enforcement skipped cloud summarization & embeddings for explicit private memory.")
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with self._db.conn() as c:
                    c.execute(
                        "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (timestamp, safe_summary, json.dumps(["Reddy"]), "[]", active_project, "[]", "Private Memory", 0.0, 9, "focused", "", "[]"),
                    )
                return safe_summary
            raw_res = _summarize_with_gateway(prompt)
            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                return ""
            res = safe_parse_json_dict(raw_res) or {}
            
            summary = res.get("summary", "")
            if not summary:
                summary = text.replace("remember this", "").strip(" :") or text.strip()
                
            people = json.dumps(res.get("people", ["Reddy"]))
            applications = json.dumps(res.get("applications", []))
            project = res.get("project", active_project)
            websites = json.dumps(res.get("websites", []))
            topic = res.get("topic", "Explicit Memory")
            importance = int(res.get("importance", 9))
            emotion = res.get("emotion", "focused")
            follow_up = res.get("follow_up", "")
            
            text_to_embed = f"Summary: {summary}. Topic: {topic}. Project: {project}."
            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                return ""
            from providers.llm.gateway import generate_embeddings
            embed_res = generate_embeddings(text_to_embed)
            embedding = json.dumps(embed_res.get("embedding", []))
            
            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                return ""
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (timestamp, summary, people, applications, project, websites, topic, 0.0, importance, emotion, follow_up, embedding)
                )
            logger.info(f"[EpisodicMemory] Explicit memory saved: '{summary}'")
            return summary
        except Exception as e:
            bg_gen = _current_bg_gen()
            if bg_gen is not None and is_episodic_shutting_down(bg_gen):
                return ""
            logger.error(f"[EpisodicMemory] Failed to create explicit memory: {e}")
            fallback_summary = text.replace("remember this", "").strip(" :")
            try:
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with self._db.conn() as c:
                    c.execute(
                        "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (timestamp, fallback_summary, json.dumps(["Reddy"]), "[]", active_project, "[]", "Explicit Memory", 0.0, 9, "focused", "", "[]")
                      )
            except Exception as db_err:
                logger.error(f"[EpisodicMemory] Fallback write failed: {db_err}")
            return fallback_summary

    def retrieve_relevant_memories(self, query: str, active_project: str = "global", limit: int = 5, threshold: float = 0.7) -> List[Dict[str, Any]]:
        """Performs local vector retrieval with cosine similarity (local-only keyword match for private queries)."""
        if _contains_private_memory_or_secret(query):
            q_terms = {w.lower() for w in re.findall(r"[a-zA-Z0-9_]+", query or "") if len(w) >= 3}
            matched: List[Dict[str, Any]] = []
            try:
                with self._db.conn() as c:
                    rows = c.execute("SELECT * FROM episodic_memories").fetchall()
                for r in rows:
                    d = dict(r)
                    hay = f"{d.get('summary', '')} {d.get('topic', '')}".lower()
                    score = sum(1 for t in q_terms if t in hay)
                    if score > 0:
                        d["similarity"] = min(0.95, score / max(1, len(q_terms)))
                        d.pop("embedding", None)
                        matched.append(d)
                matched.sort(key=lambda x: x["similarity"], reverse=True)
                return matched[:limit]
            except Exception as e:
                logger.error(f"[EpisodicMemory] Local private query fallback failed: {e}")
                return []
        try:
            from providers.llm.gateway import generate_embeddings
            embed_res = generate_embeddings(query)
            query_embedding = embed_res.get("embedding", [])
        except Exception as e:
            logger.error(f"[EpisodicMemory] Failed to generate embedding for query: {e}")
            return []
            
        if not query_embedding:
            return []
            
        memories = []
        try:
            with self._db.conn() as c:
                rows = c.execute("SELECT * FROM episodic_memories").fetchall()
            for r in rows:
                d = dict(r)
                try:
                    d["people"] = json.loads(d["people"])
                    d["applications"] = json.loads(d["applications"])
                    d["websites"] = json.loads(d["websites"])
                    d["embedding"] = json.loads(d["embedding"])
                except Exception:
                    d["people"] = []
                    d["applications"] = []
                    d["websites"] = []
                    d["embedding"] = []
                memories.append(d)
        except Exception as e:
            logger.error(f"[EpisodicMemory] Failed to query memories from DB: {e}")
            return []
            
        scored_memories = []
        for m in memories:
            if not m["embedding"]:
                continue
            sim = cosine_similarity(query_embedding, m["embedding"])
            if sim >= threshold:
                m["similarity"] = sim
                scored_memories.append(m)
                
        scored_memories.sort(key=lambda x: x["similarity"], reverse=True)
        
        for m in scored_memories:
            m.pop("embedding", None)
            
        return scored_memories[:limit]

    def generate_daily_summary(self, date_str: str = None) -> str:
        """Consolidates all episodic memories of a given date into a markdown list summary."""
        if not date_str:
            date_str = datetime.now().strftime("%Y-%m-%d")
            
        try:
            with self._db.conn() as c:
                rows = c.execute(
                    "SELECT * FROM episodic_memories WHERE timestamp LIKE ? ORDER BY timestamp ASC",
                    (f"{date_str}%",)
                ).fetchall()
            memories = [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[EpisodicMemory] Failed to fetch memories for summary on {date_str}: {e}")
            return ""
            
        if not memories:
            logger.info(f"[EpisodicMemory] No episodic memories for {date_str}. Skipping summary.")
            return ""
            
        mem_lines = []
        all_apps = set()
        for m in memories:
            mem_lines.append(f"- {m['summary']} (Topic: {m['topic']}, Project: {m['project']})")
            try:
                apps = json.loads(m['applications'])
                all_apps.update(apps)
            except Exception:
                pass
                
        memories_str = "\n".join(mem_lines)
        
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d")
            date_display = dt.strftime("%B %d")
        except Exception:
            date_display = date_str
            
        prompt = f"""You are the Episodic Memory Manager for sam.
Generate a cohesive daily summary for Reddy of the activities done on {date_display} based on the following list of episodic memories recorded throughout the day:

Episodic Memories:
{memories_str}
Applications used: {list(all_apps)}

Please generate a summary of the day in this exact markdown format (with bullet points and list of applications/tools):
{date_display} Summary
- <Highlight 1>
- <Highlight 2>
- <Highlight 3>
- ...
- Used <list of applications/tools used>

Example:
June 24 Summary
- Implemented Conversation Manager
- Built Desktop Context Manager
- Discussed future Vision system
- Planned local AI migration
- Used VS Code, GitHub and Spotify

Only return the formatted markdown text and nothing else. Do not include markdown code block syntax or extra text.
"""
        try:
            if _contains_private_memory_or_secret(memories_str):
                logger.info("[EpisodicMemory] Compiling local daily summary without cloud egress due to private memory content.")
                bullets = "\n".join(f"- {m.get('summary', '')}" for m in memories if m.get("summary"))
                return f"{date_display} Summary\n{bullets}".strip()
            raw_res = _summarize_with_gateway(prompt)
            summary_text = _strip_code_fences(raw_res)
            
            if summary_text:
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with self._db.conn() as c:
                    c.execute(
                        "INSERT INTO daily_summaries (date, summary_text, timestamp) "
                        "VALUES (?, ?, ?) "
                        "ON CONFLICT(date) DO UPDATE SET summary_text=excluded.summary_text, timestamp=excluded.timestamp",
                        (date_str, summary_text, timestamp)
                    )
                logger.info(f"[EpisodicMemory] Daily summary generated for {date_str}")
                return summary_text
        except Exception as e:
            logger.error(f"[EpisodicMemory] Failed to generate daily summary for {date_str}: {e}")
            
        return ""

    def get_yesterday_summary(self) -> Optional[str]:
        # Retrieves or compiles yesterday daily memory digest
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        
        try:
            with self._db.conn() as c:
                row = c.execute("SELECT summary_text FROM daily_summaries WHERE date = ?", (yesterday,)).fetchone()
            if row:
                return row["summary_text"]
        except Exception as e:
            logger.error(f"[EpisodicMemory] Failed to fetch yesterday's summary: {e}")
            
        summary = self.generate_daily_summary(yesterday)
        if summary:
            return summary
            
        try:
            with self._db.conn() as c:
                row = c.execute("SELECT summary_text FROM daily_summaries ORDER BY date DESC LIMIT 1").fetchone()
            if row:
                return row["summary_text"]
        except Exception as e:
            logger.error(f"[EpisodicMemory] Fallback fetch for latest summary failed: {e}")
            
        return None

_manager: Optional[EpisodicMemoryManager] = None
_manager_lock = threading.Lock()

def get_episodic_memory_manager() -> EpisodicMemoryManager:
    """Return the shared global EpisodicMemoryManager instance."""
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = EpisodicMemoryManager()
    return _manager


def reset_episodic_memory_manager(target_db_path: Optional[str] = None) -> None:
    """Resets the shared EpisodicMemoryManager singleton cleanly (optionally scoped to target_db_path)."""
    global _manager
    with _manager_lock:
        if _manager is not None and target_db_path is not None:
            cur_path = getattr(getattr(_manager, "_db", None), "path", None)
            if cur_path and os.path.abspath(str(cur_path)) != os.path.abspath(str(target_db_path)):
                return
        _manager = None
