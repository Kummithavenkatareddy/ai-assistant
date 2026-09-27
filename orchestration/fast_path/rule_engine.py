"""
RuleEngine for processing deterministic commands locally before falling back to Gemini.
"""

import json
import os
import re
from typing import Optional, Any
from core.intent_result import IntentResult

# Absolute path to apps.json config
_APPS_JSON_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "config", "apps.json"
)

_NAMED_URLS = {
    "youtube", "github", "google", "gmail", "maps", "reddit", "twitter", "linkedin",
    "prime", "prime video", "hotstar", "bookmyshow", "bms", "abhibus", "redbus"
}
_TLDS = {".com", ".org", ".net", ".io", ".in", ".co", ".edu", ".gov", ".xyz", ".me"}
_IGNORED_CONTACTS = {"me", "us", "him", "her", "them", "it", "a", "an", "the", "some", "any", "my", "your", "his", "their", "our"}


class RuleEngine:
    """
    Local RuleEngine for matching deterministic voice commands before calling Gemini.
    """

    def __init__(self) -> None:
        # Specific app mappings requested by the user
        self.open_app_rules = {
            "open chrome": ("open_chrome", "chrome"),
            "open vscode": ("open_vscode", "vscode"),
            "open calculator": ("open_calculator", "calculator"),
            "open notepad": ("open_notepad", "notepad"),
            "open spotify": ("open_spotify", "spotify"),
            "open file explorer": ("open_file_explorer", "file_explorer"),
            "open paint": ("open_paint", "paint"),
            "open whatsapp": ("open_whatsapp", "whatsapp"),
        }

    def _load_apps(self) -> dict:
        """Load the registered apps from config/apps.json."""
        try:
            with open(_APPS_JSON_PATH, "r", encoding="utf-8") as f:
                return json.load(f).get("apps", {})
        except Exception:
            return {}

    def _get_app_key(self, target: str) -> Optional[str]:
        """
        Check if target matches an app key or display name.
        Returns the normalized app key if matched, else None.
        """
        apps = self._load_apps()
        target_lower = target.lower().strip()
        
        # 1. Check registered config apps
        for key, cfg in apps.items():
            if key.lower() == target_lower:
                return key.lower()
            display_name = cfg.get("display_name", "")
            if display_name and display_name.lower() == target_lower:
                return key.lower()
                
        # 2. Check dynamic Start Menu shortcuts via AppResolver
        try:
            from core.app_resolver import get_app_resolver
            resolver = get_app_resolver()
            with resolver._cache_lock:
                if target_lower in resolver.start_menu_cache:
                    return target_lower
        except Exception:
            pass

        return None

    def _is_url(self, target: str) -> bool:
        """Check if the target string looks like a website or a named URL shortcut."""
        target_lower = target.lower().strip()
        if target_lower in _NAMED_URLS:
            return True
        if target_lower.startswith(("http://", "https://", "www.")):
            return True
        if any(target_lower.endswith(tld) for tld in _TLDS):
            return True
        if re.search(r'\.[a-z]{2,6}$', target_lower):
            return True
        return False

    def _has_memory(self, query: str) -> bool:
        """Check if the memory database has any record matching the query."""
        try:
            from memory.memory_manager import get_memory
            mem = get_memory()
            if mem.contacts.search(query):
                return True
            if mem.shortcuts.search(query):
                return True
            if mem.preferences.get(query) is not None:
                return True
        except Exception:
            pass
        return False

    def _infer_category(self, key: str, value: str) -> str:
        """Infer memory category (contact, shortcut, preference) based on key and value."""
        key_lower = key.lower().strip()
        val_lower = value.lower().strip()
        
        if (
            "folder" in key_lower or "path" in key_lower or "shortcut" in key_lower or "directory" in key_lower or
            "folder" in val_lower or "path" in val_lower or "directory" in val_lower or
            val_lower.startswith("/") or re.match(r'^[a-z]:\\', val_lower, re.IGNORECASE) or
            val_lower.startswith("\\\\")
        ):
            return "shortcut"
            
        relations = {
            "friend", "classmate", "representative", "teacher", "brother", "sister",
            "mother", "father", "parent", "boss", "colleague", "manager", "neighbour",
            "partner", "wife", "husband", "son", "daughter"
        }
        if any(rel in val_lower for rel in relations):
            return "contact"
            
        try:
            from memory.memory_manager import get_memory
            if get_memory().contacts.get(key) is not None:
                return "contact"
        except Exception:
            pass
            
        return "preference"

    def match(self, text: str) -> Optional[IntentResult]:
        """
        Match natural language commands against deterministic local rules.
        
        Args:
            text: The voice command string from the user.
            
        Returns:
            IntentResult if matched, or None if it should fall back to Gemini.
        """
        from logs.logger import logger

        if not text or not text.strip():
            return None
            
        # Normalize text only for simple open app mappings checking to allow case-insensitive exact matching
        norm_text = " ".join(text.lower().strip().split())

        # 1. Specific App launching rules
        if norm_text in self.open_app_rules:
            action, target = self.open_app_rules[norm_text]
            logger.info(f"[RuleEngine] Matched: {norm_text}")
            return IntentResult(
                action=action,
                parameters={"target": target},
                target=target,
                source="rule_engine",
                confidence=1.0
            )

        # For all other rules, preserve the original case to capture names, queries and messages correctly
        clean_text = text.strip()

        # 2. General application opening (fallback for other apps)
        m = re.match(r'^(?:open|launch)\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            target = m.group(1).strip()
            # Check if it is a website
            if self._is_url(target):
                return IntentResult(action="browser_open", parameters={"url": target}, source="rule_engine", confidence=1.0)
            # Check if it is a registered desktop app
            app_key = self._get_app_key(target)
            if app_key:
                return IntentResult(action="open_app", parameters={"target": app_key}, source="rule_engine", confidence=1.0)
                
        # Pattern: go to <target> (always browser_open)
        m = re.match(r'^go\s+to\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            target = m.group(1).strip()
            return IntentResult(action="browser_open", parameters={"url": target}, source="rule_engine", confidence=1.0)
            
        # Pattern: close/quit/exit <target>
        m = re.match(r'^(?:close|quit|exit)\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            target = m.group(1).strip()
            app_key = self._get_app_key(target)
            if app_key:
                return IntentResult(action="close_app", parameters={"target": app_key}, source="rule_engine", confidence=1.0)

        # 3. Browser Search & Capabilities
        # Pattern: play <query> [by <channel>] on youtube
        m = re.match(r'^play\s+(.+?)(?:\s+by\s+(.+?))?\s+(?:on|in)\s+(?:youtube|yt)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="browser_play",
                parameters={"query": m.group(1).strip(), "channel": m.group(2).strip() if m.group(2) else None, "site": "youtube"},
                source="rule_engine",
                confidence=1.0
            )

        # Pattern: find/show movies or tickets on BookMyShow
        m = re.match(r'^(?:find|show|search)\s+(?:for\s+)?(.+?)\s+(?:tickets\s+)?(?:on\s+bookmyshow|on\s+bms)(?:\s+in\s+(.+))?$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="movie_search",
                parameters={"query": m.group(1).strip(), "city": m.group(2).strip() if m.group(2) else "", "site": "bookmyshow"},
                source="rule_engine",
                confidence=1.0
            )

        # Pattern: find/show buses from <origin> to <destination> [date]
        m = re.match(r'^(?:find|show|search)\s+buses\s+from\s+(.+?)\s+to\s+(.+?)(?:\s+(tomorrow|today|tonight|day after tomorrow|this \w+|next \w+))?$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="bus_search",
                parameters={"origin": m.group(1).strip(), "destination": m.group(2).strip(), "travel_date": m.group(3).strip() if m.group(3) else "today", "site": "abhibus"},
                source="rule_engine",
                confidence=1.0
            )

        # Pattern: search <engine> for <query>
        m = re.match(r'^search\s+(google|youtube|bing|github|hotstar|prime|prime\s+video|bookmyshow|bms|abhibus|redbus)\s+for\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            site_alias = m.group(1).lower().replace(" ", "")
            if site_alias == "primevideo":
                site_alias = "prime"
            elif site_alias == "bms":
                site_alias = "bookmyshow"
            return IntentResult(
                action="browser_search",
                parameters={"engine": site_alias, "query": m.group(2).strip()},
                source="rule_engine",
                confidence=1.0
            )
            
        # Spotify Automation Rules
        # Pattern: open/launch/start spotify and play/listen to <query>
        m = re.match(r'^(?:open|launch|start)\s+spotify\s+(?:and|then|\,)\s+(?:play|listen\s+to)\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            clean_q = re.sub(r'^(?:the\s+)?(?:song\s+)?', '', m.group(1).strip(), flags=re.IGNORECASE).strip()
            return IntentResult(
                action="spotify_play",
                parameters={"query": clean_q or m.group(1).strip()},
                source="rule_engine",
                confidence=1.0
            )

        # Pattern: play <query> on/in spotify
        m = re.match(r'^play\s+(.+?)\s+(?:on|in)\s+spotify$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="spotify_play",
                parameters={"query": m.group(1).strip()},
                source="rule_engine",
                confidence=1.0
            )

        # Pattern: direct play/listen to <query> (e.g. play yeshanagula, play nee gundelona)
        m = re.match(r'^(?:play|listen\s+to)\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            raw_q = m.group(1).strip()
            if raw_q.lower() not in ("spotify", "music", "the music", "result", "the first result", "first result", "the result"):
                clean_q = re.sub(r'^(?:the\s+)?(?:song\s+)?', '', raw_q, flags=re.IGNORECASE).strip()
                clean_q = re.sub(r'\s+(?:on|in)\s+spotify$', '', clean_q, flags=re.IGNORECASE).strip()
                return IntentResult(
                    action="spotify_play",
                    parameters={"query": clean_q or raw_q},
                    source="rule_engine",
                    confidence=1.0
                )

        # Pattern: search spotify for <query> or search for <query> on spotify
        m = re.match(r'^(?:search\s+spotify\s+for\s+(.+)|search\s+for\s+(.+?)\s+(?:on|in)\s+spotify)$', clean_text, re.IGNORECASE)
        if m:
            q = (m.group(1) or m.group(2) or "").strip()
            return IntentResult(
                action="spotify_search",
                parameters={"query": q},
                source="rule_engine",
                confidence=1.0
            )

        # Pattern: play the first result / play first result / play result
        if re.match(r'^play\s+(?:the\s+)?(?:first\s+)?result$', clean_text, re.IGNORECASE):
            return IntentResult(
                action="spotify_play",
                parameters={},
                source="rule_engine",
                confidence=1.0
            )

        # Pattern: search for <query> on <engine>
        m = re.match(r'^search\s+for\s+(.+?)\s+on\s+(google|youtube|bing|github|hotstar|prime|prime\s+video|bookmyshow|bms|abhibus|redbus)$', clean_text, re.IGNORECASE)
        if m:
            site_alias = m.group(2).lower().replace(" ", "")
            if site_alias == "primevideo":
                site_alias = "prime"
            elif site_alias == "bms":
                site_alias = "bookmyshow"
            return IntentResult(
                action="browser_search",
                parameters={"engine": site_alias, "query": m.group(1).strip()},
                source="rule_engine",
                confidence=1.0
            )
            
        # Pattern: search <query> (defaults to google, unless spotify is targeted)
        m = re.match(r'^search\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            raw_q = m.group(1).strip()
            if "spotify" in raw_q.lower():
                clean_sq = re.sub(r'\b(?:on|in|for)\s+spotify\b', '', raw_q, flags=re.IGNORECASE).strip()
                clean_sq = re.sub(r'^\s*spotify\s+(?:for\s+)?', '', clean_sq, flags=re.IGNORECASE).strip()
                return IntentResult(
                    action="spotify_search",
                    parameters={"query": clean_sq or raw_q},
                    source="rule_engine",
                    confidence=1.0
                )
            return IntentResult(
                action="browser_search",
                parameters={"engine": "google", "query": raw_q},
                source="rule_engine",
                confidence=1.0
            )

        # 4. WhatsApp Send
        # Pattern: send [a] message to <contact> : <message>
        m = re.match(r'^(?:send\s+(?:a\s+)?message\s+to|message)\s+([^:]+?)\s*:\s*(.+)$', clean_text, re.IGNORECASE)
        if m:
            contact = m.group(1).strip()
            if contact.lower() not in _IGNORED_CONTACTS:
                return IntentResult(
                    action="whatsapp_send",
                    parameters={"contact": contact, "message": m.group(2).strip()},
                    source="rule_engine",
                    confidence=1.0
                )
            
        # Pattern: send [a] message to <contact> saying <message>
        m = re.match(r'^(?:send\s+(?:a\s+)?message\s+to|message)\s+(.+?)\s+saying\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            contact = m.group(1).strip()
            if contact.lower() not in _IGNORED_CONTACTS:
                return IntentResult(
                    action="whatsapp_send",
                    parameters={"contact": contact, "message": m.group(2).strip()},
                    source="rule_engine",
                    confidence=1.0
                )
            
        # Pattern: tell <contact> that <message>
        m = re.match(r'^tell\s+(.+?)\s+that\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            contact = m.group(1).strip()
            if contact.lower() not in _IGNORED_CONTACTS:
                return IntentResult(
                    action="whatsapp_send",
                    parameters={"contact": contact, "message": m.group(2).strip()},
                    source="rule_engine",
                    confidence=1.0
                )
            
        # Pattern: tell <contact> <message>
        m = re.match(r'^tell\s+(\w+)\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            contact = m.group(1).strip()
            if contact.lower() not in _IGNORED_CONTACTS:
                return IntentResult(
                    action="whatsapp_send",
                    parameters={"contact": contact, "message": m.group(2).strip()},
                    source="rule_engine",
                    confidence=1.0
                )

        # 5. Memory Store
        # Pattern: remember that <key> is <value>
        m = re.match(r'^remember\s+that\s+(.+?)\s+is\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            key, value = m.group(1).strip(), m.group(2).strip()
            category = self._infer_category(key, value)
            return IntentResult(
                action="memory_store",
                parameters={"category": category, "key": key, "value": value},
                source="rule_engine",
                confidence=1.0
            )
            
        # Pattern: remember <key> is <value>
        m = re.match(r'^remember\s+(.+?)\s+is\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            key, value = m.group(1).strip(), m.group(2).strip()
            category = self._infer_category(key, value)
            return IntentResult(
                action="memory_store",
                parameters={"category": category, "key": key, "value": value},
                source="rule_engine",
                confidence=1.0
            )
            
        # Pattern: store <key> as <value> in <category>
        m = re.match(r'^store\s+(.+?)\s+as\s+(.+?)\s+in\s+(contact|preference|shortcut|person|people|path|folder|location)$', clean_text, re.IGNORECASE)
        if m:
            key, value, cat_raw = m.group(1).strip(), m.group(2).strip(), m.group(3).strip().lower()
            if cat_raw in ("contact", "person", "people"):
                category = "contact"
            elif cat_raw in ("shortcut", "path", "folder", "location"):
                category = "shortcut"
            else:
                category = "preference"
            return IntentResult(
                action="memory_store",
                parameters={"category": category, "key": key, "value": value},
                source="rule_engine",
                confidence=1.0
            )
            
        # Pattern: store <key> as <value>
        m = re.match(r'^store\s+(.+?)\s+as\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            key, value = m.group(1).strip(), m.group(2).strip()
            category = self._infer_category(key, value)
            return IntentResult(
                action="memory_store",
                parameters={"category": category, "key": key, "value": value},
                source="rule_engine",
                confidence=1.0
            )

        # 6. Memory Forget
        # Pattern: forget <category> <key>
        m = re.match(r'^forget\s+(contact|preference|shortcut)\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="memory_forget",
                parameters={"category": m.group(1).lower(), "key": m.group(2).strip()},
                source="rule_engine",
                confidence=1.0
            )
            
        # Pattern: delete memory of <category> <key>
        m = re.match(r'^delete\s+memory\s+of\s+(contact|preference|shortcut)\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="memory_forget",
                parameters={"category": m.group(1).lower(), "key": m.group(2).strip()},
                source="rule_engine",
                confidence=1.0
            )
            
        # Pattern: delete memory of <key>
        m = re.match(r'^delete\s+memory\s+of\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="memory_forget",
                parameters={"category": "", "key": m.group(1).strip()},
                source="rule_engine",
                confidence=1.0
            )
            
        # Pattern: forget <key>
        m = re.match(r'^forget\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="memory_forget",
                parameters={"category": "", "key": m.group(1).strip()},
                source="rule_engine",
                confidence=1.0
            )

        # 7. Memory Recall
        # Pattern: recall <query>
        m = re.match(r'^recall\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(action="memory_recall", parameters={"query": m.group(1).strip()}, source="rule_engine", confidence=1.0)
            
        # Pattern: look up / lookup <query>
        m = re.match(r'^look\s*up\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(action="memory_recall", parameters={"query": m.group(1).strip()}, source="rule_engine", confidence=1.0)
            
        # Pattern: remember <query> (non-store recall fallback)
        m = re.match(r'^remember\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(action="memory_recall", parameters={"query": m.group(1).strip()}, source="rule_engine", confidence=1.0)
            
        # Pattern: what/who is <query>?
        m = re.match(r'^(?:what|who)\s+is\s+(.+?)\??$', clean_text, re.IGNORECASE)
        if m:
            query = m.group(1).strip()
            if self._has_memory(query):
                return IntentResult(action="memory_recall", parameters={"query": query}, source="rule_engine", confidence=1.0)

        # 8. Terminal Run
        # Pattern: run <command>
        m = re.match(r'^run\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(action="terminal_run", parameters={"command": m.group(1).strip()}, source="rule_engine", confidence=1.0)
            
        # Pattern: execute <command>
        m = re.match(r'^execute\s+(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(action="terminal_run", parameters={"command": m.group(1).strip()}, source="rule_engine", confidence=1.0)

        # 9a. Describe Screen
        # Pattern: describe my screen / what am I looking at / what do you see
        m = re.match(
            r'^(?:describe\s+(?:my\s+)?screen|what\s+am\s+i\s+looking\s+at\??|'
            r'what\s+do\s+you\s+see\??|what\s+can\s+you\s+see\??|'
            r'what(?:\'s|\s+is)\s+on\s+(?:my\s+)?screen\??)$',
            clean_text, re.IGNORECASE
        )
        if m:
            return IntentResult(action="describe_screen", parameters={"question": "Describe everything visible on my screen."}, source="rule_engine", confidence=1.0)

        # 9b. Screen Summary
        # Pattern: summarize this page / summarize what I'm viewing / explain this screen
        m = re.match(
            r'^(?:summarize\s+(?:this\s+)?(?:page|screen)|summarize\s+what\s+i(?:\'m|\s+am)\s+(?:viewing|seeing|looking\s+at)|'
            r'explain\s+(?:this\s+)?screen|give\s+me\s+a\s+summary\s+of\s+(?:this\s+)?(?:page|screen))$',
            clean_text, re.IGNORECASE
        )
        if m:
            return IntentResult(action="screen_summary", parameters={"question": "Summarize what is on my screen."}, source="rule_engine", confidence=1.0)

        # 9c. Screen Error Analysis
        # Pattern: what error is this / explain this error / analyze this error
        m = re.match(
            r'^(?:what\s+error\s+is\s+(?:this|that|shown)\??|explain\s+(?:this|that|the)\s+error|'
            r'analyze\s+(?:this|that|the)\s+error|what(?:\'s|\s+is)\s+(?:the|this)\s+error\??|'
            r'what\s+went\s+wrong\??)$',
            clean_text, re.IGNORECASE
        )
        if m:
            return IntentResult(action="screen_error_analysis", parameters={"question": "Identify and explain any errors visible on my screen."}, source="rule_engine", confidence=1.0)

        # 9d. General Screen Analyze (catch-all)
        # Pattern: analyze screen to/for/and <question>
        m = re.match(r'^(?:analyze\s+screen\s+(?:to|for|and)\s+|analyze\s+screen\s*:\s*)(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(action="screen_analyze", parameters={"question": m.group(1).strip()}, source="rule_engine", confidence=1.0)
            
        # Pattern: analyze screen
        m = re.match(r'^analyze\s+screen$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(action="screen_analyze", parameters={"question": "What is on my screen?"}, source="rule_engine", confidence=1.0)

        # 10. Click Element
        # Pattern: click [on] [the] <target> / tap [on] [the] <target>
        m = re.match(r'^(?:click\s+(?:on\s+)?|tap\s+(?:on\s+)?)(?:the\s+)?(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(action="click_element", parameters={"target": m.group(1).strip()}, source="rule_engine", confidence=1.0)

        # 11. Input Text
        # Pattern: type/input/enter <text> in/into/on <target>
        m = re.match(r'^(?:type|input|enter)\s+(.+?)\s+(?:in|into|on)\s+(?:the\s+)?(.+)$', clean_text, re.IGNORECASE)
        if m:
            return IntentResult(
                action="input_text",
                parameters={"text": m.group(1).strip(), "target": m.group(2).strip()},
                source="rule_engine",
                confidence=1.0
            )

        # No local rule matched, fallback to Gemini
        return None
