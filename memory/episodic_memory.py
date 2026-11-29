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


def _summarize_with_gateway(prompt: str) -> str:
    from providers.llm.gateway import generate_chat
    res = generate_chat(prompt=prompt, temperature=0.2)
    return str(res.get("text") or "") if isinstance(res, dict) else str(res or "")


def _sanitize_text(text: str) -> str:
    """Sanitizes API keys, Bearer tokens, and secrets from episodic text before recording."""
    if not text or not isinstance(text, str):
        return ""
    res = text
    for key_env in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "SPOTIFY_CLIENT_SECRET", "ELEVENLABS_API_KEY", "PICOVOICE_ACCESS_KEY"):
        k_val = os.getenv(key_env, "").strip("'\" \t\r\n")
        if k_val and len(k_val) > 6 and k_val in res:
            res = res.replace(k_val, f"{k_val[:3]}...{k_val[-3:]}")
    res = re.sub(r'Bearer\s+[A-Za-z0-9\-._~+/]+=*', 'Bearer [REDACTED]', res)
    return res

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
            title = new_context.get("window_title", "")
            url = new_context.get("browser_url", "None")
            workspace = new_context.get("workspace", "None")
            active_file = new_context.get("active_file", "None")
            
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
                    
                    threading.Thread(
                        target=self._commit_episode_in_background,
                        args=(episode_to_commit, reason),
                        daemon=True,
                        name="CommitEpisodeThread"
                    ).start()
                else:
                    self.current_episode.foreground_app = app
                    self.current_episode.window_title = title
                    self.current_episode.browser_url = url
                    self.current_episode.workspace = workspace
                    self.current_episode.active_file = active_file

    def log_command(self, command: str, action: str, result: str) -> None:
        """Logs an action executed by the assistant to the current episode."""
        clean_command = _sanitize_text(command)
        with self._lock:
            self.current_episode.commands_run.append({
                "command": clean_command,
                "action": action,
                "result": result,
                "timestamp": datetime.now().strftime("%H:%M:%S")
            })

    def log_conversation_message(self, role: str, content: str) -> None:
        """Logs chat interactions to the current episode and scans for contacts/people mentioned."""
        clean_content = _sanitize_text(content)
        with self._lock:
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
            threading.Thread(
                target=self._commit_episode_in_background,
                args=(episode_to_commit, reason),
                daemon=True,
                name="CommitEpisodeThread"
            ).start()

    def _commit_episode_in_background(self, episode: EpisodeState, reason: str) -> None:
        duration = time.time() - episode.start_time
        if duration < 30.0 and not episode.commands_run and not episode.conversations:
            logger.debug(f"[EpisodicMemory] Discarding brief/idle episode ({duration:.1f}s).")
            return
        self._create_memory_from_episode(episode, duration, reason)

    def _create_memory_from_episode(self, episode: EpisodeState, duration: float, reason: str) -> None:
        commands_str = ""
        for cmd in episode.commands_run[-10:]:
            commands_str += f"- [{cmd.get('timestamp')}] Command: '{cmd.get('command')}', Action: '{cmd.get('action')}', Result: '{cmd.get('result')}'\n"
            
        conv_str = ""
        for msg in episode.conversations[-10:]:
            conv_str += f"{msg['role'].capitalize()}: {msg['content']}\n"
            
        active_project = _resolve_active_project()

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
            raw_res = _summarize_with_gateway(prompt)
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
            topic = res.get("topic", "")
            importance = int(res.get("importance", 5))
            emotion = res.get("emotion", "neutral")
            follow_up = res.get("follow_up", "")
            
            text_to_embed = f"Summary: {summary}. Topic: {topic}. Project: {project}."
            if res.get("people"):
                text_to_embed += f" People: {', '.join(res.get('people'))}."
            if res.get("applications"):
                text_to_embed += f" Applications: {', '.join(res.get('applications'))}."
                
            from providers.llm.gateway import generate_embeddings
            embed_res = generate_embeddings(text_to_embed)
            embedding = json.dumps(embed_res.get("embedding", []))
            
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding)
                )
            logger.info(f"[EpisodicMemory] Created new memory: '{summary}'")
        except Exception as e:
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
            raw_res = _summarize_with_gateway(prompt)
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
            from providers.llm.gateway import generate_embeddings
            embed_res = generate_embeddings(text_to_embed)
            embedding = json.dumps(embed_res.get("embedding", []))
            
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
        """Performs local vector retrieval with cosine similarity on sqlite-stored embedding arrays."""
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
