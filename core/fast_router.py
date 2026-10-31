"""
Fast Intent Router for Sam.
Provides deterministic, sub-millisecond intent classification for direct desktop commands,
app launches, browser actions, WhatsApp messages, and system controls before LLM reasoning.
"""

import re
from typing import Optional, Dict, Any, List
from logs.logger import logger

OPEN_APPS = {
    "chrome": ["open chrome", "launch chrome", "start chrome", "open browser", "open google chrome"],
    "spotify": ["open spotify", "launch spotify", "start spotify", "play spotify"],
    "vscode": ["open vscode", "open vs code", "open visual studio code", "launch vscode", "launch vs code", "start vscode", "start vs code", "open code"],
    "notepad": ["open notepad", "launch notepad", "start notepad"],
    "calculator": ["open calculator", "launch calculator", "start calculator", "open calc"],
    "whatsapp": ["open whatsapp", "launch whatsapp", "start whatsapp"],
    "file_explorer": ["open explorer", "open file explorer", "open files"],
    "word": ["open word", "launch word", "start word", "open microsoft word", "open ms word", "open winword"],
    "excel": ["open excel", "launch excel", "start excel", "open microsoft excel", "open ms excel"],
    "powerpoint": ["open powerpoint", "launch powerpoint", "start powerpoint", "open ppt", "open microsoft powerpoint", "open ms powerpoint"],
    "paint": ["open paint", "launch paint", "start paint", "open mspaint"]
}


def normalize_addressing(text: str) -> str:
    """
    Strips leading or trailing conversational addressing phrases (e.g. 'Hey Sam,', ', Sam')
    while preserving the core command text.
    """
    if not text:
        return ""
    clean = text.strip()

    # 1. Prefix addressing: e.g. "Hey Sam, open Word" or "Sam, open Word" or "Ok Sam open Word"
    m_prefix = re.match(r'^(?:hey|hi|hello|ok|okay)?\s*\bsam\b[,:\s]+\s*', clean, re.IGNORECASE)
    if m_prefix:
        remainder = clean[m_prefix.end():].strip()
        if remainder:
            clean = remainder

    # 2. Suffix addressing: e.g. "Open Word, Sam." or "Open Word, hey Sam" or "Open Word Sam"
    m_suffix = re.search(r'[,:\s]+\s*(?:hey|hi|hello|ok|okay)?\s*\bsam\b[.!?]*$', clean, re.IGNORECASE)
    if m_suffix:
        prefix_part = clean[:m_suffix.start()].strip()
        if prefix_part:
            clean = prefix_part

    return clean

SYSTEM_ACTIONS = {
    "volume_up": ["volume up", "increase volume", "louder", "turn it up"],
    "volume_down": ["volume down", "decrease volume", "softer", "turn it down", "quieter"],
    "mute": ["mute", "silence", "turn off sound"],
    "unmute": ["unmute", "turn on sound"],
    "close_window": ["close window", "close current window", "close this window", "close the window"],
    "lock_screen": ["lock screen", "lock computer", "lock pc", "lock windows"]
}

BROWSER_SITES = {
    "youtube": "https://www.youtube.com",
    "github": "https://github.com",
    "google": "https://www.google.com",
    "chatgpt": "https://chat.openai.com",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "gmail": "https://mail.google.com",
    "chrome settings": "chrome://settings",
    "settings": "chrome://settings"
}


def fast_classify_intent(text: str) -> Dict[str, Any]:
    """
    Classifies a user utterance deterministically into ACTION, CHAT, or COMPLEX.
    
    Returns:
        dict with keys:
            - classification: 'ACTION' | 'CHAT' | 'COMPLEX'
            - intent_type: str (e.g. 'browser_open', 'open_app', 'whatsapp_send', 'system_action', 'chat_query')
            - plan: List[dict] (action step dicts if ACTION)
            - response: str (acknowledgment or direct chat response)
            - required_resources: List[str]
    """
    if not text or not text.strip():
        return {
            "classification": "CHAT",
            "intent_type": "empty",
            "plan": [],
            "response": "",
            "required_resources": []
        }

    norm_text = normalize_addressing(text)
    clean_text = norm_text.lower().strip().rstrip(".!?")

    # Strip conversational transition prefixes (e.g. "can you", "could you", "now", "please", "then", "just", "so", "next,")
    m_trans = re.match(r'^(?:can\s+you(?:\s+please)?|could\s+you(?:\s+please)?|would\s+you(?:\s+please)?|will\s+you(?:\s+please)?|now|please|then|just|so|next(?=[,:]|\s+(?:can|could|would|will|please|open|launch|start|search|play|go|visit|send|do|run|create|write)))[,:\s]+\s*', clean_text, re.IGNORECASE)
    if m_trans:
        trans_stripped = clean_text[m_trans.end():].strip()
        if trans_stripped:
            clean_text = trans_stripped

    # Strip optional conversational polite suffixes (e.g. "please")
    m_polite_suffix = re.search(r'[,:\s]+\s*please[.!?]*$', clean_text, re.IGNORECASE)
    if m_polite_suffix:
        suffix_stripped = clean_text[:m_polite_suffix.start()].strip()
        if suffix_stripped:
            clean_text = suffix_stripped

    # 1. WhatsApp Fast-Path
    try:
        from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent
        wa_parsed = parse_whatsapp_intent(text)
        if wa_parsed and not wa_parsed.get("error"):
            action = wa_parsed.get("action", "whatsapp_send")
            contact_val = wa_parsed.get("contact", "")
            message_val = wa_parsed.get("message", "")
            rec_type = wa_parsed.get("recipient_type", "CONTACT")

            if action == "whatsapp_read":
                logger.info(f"[FastRouter] Matched WhatsApp read intent for '{contact_val}'")
                return {
                    "classification": "ACTION",
                    "intent_type": "whatsapp_read",
                    "plan": [{
                        "action": "whatsapp_read",
                        "contact": contact_val,
                        "limit": wa_parsed.get("limit", 5),
                        "recipient_type": rec_type
                    }],
                    "response": f"Reading messages from {contact_val}.",
                    "required_resources": ["whatsapp"]
                }
            elif action == "whatsapp_reply":
                logger.info(f"[FastRouter] Matched WhatsApp reply intent for '{contact_val}'")
                plan = []
                if wa_parsed.get("need_read"):
                    plan.append({
                        "action": "whatsapp_read",
                        "contact": contact_val,
                        "limit": 3,
                        "recipient_type": rec_type
                    })
                plan.append({
                    "action": "whatsapp_send",
                    "contact": contact_val,
                    "message": message_val,
                    "recipient_type": rec_type,
                    "is_reply": True,
                    "auto_reply": wa_parsed.get("auto_reply", False)
                })
                return {
                    "classification": "ACTION",
                    "intent_type": "whatsapp_reply",
                    "plan": plan,
                    "response": f"Replying to {contact_val}.",
                    "required_resources": ["whatsapp", "DESKTOP_INPUT"]
                }
            else:
                if contact_val and not message_val:
                    logger.info(f"[FastRouter] Matched WhatsApp intent to '{contact_val}' missing message slot -> clarification_needed")
                    return {
                        "classification": "ACTION",
                        "intent_type": "clarification_needed",
                        "plan": [],
                        "response": f"What message should I send to {contact_val}?",
                        "question": f"What message should I send to {contact_val}?",
                        "missing_slots": ["message"],
                        "known_entities": {"contact": contact_val, "recipient_type": rec_type},
                        "required_resources": ["whatsapp"]
                    }
                elif message_val and not contact_val:
                    logger.info(f"[FastRouter] Matched WhatsApp intent missing contact slot -> clarification_needed")
                    q_text = f"Who should I send the {message_val} message to?" if len(message_val.split()) <= 3 else "Who would you like to message?"
                    return {
                        "classification": "ACTION",
                        "intent_type": "clarification_needed",
                        "plan": [],
                        "response": q_text,
                        "question": q_text,
                        "missing_slots": ["contact"],
                        "known_entities": {"message": message_val, "recipient_type": rec_type},
                        "required_resources": ["whatsapp"]
                    }
                logger.info(f"[FastRouter] Matched WhatsApp intent to '{contact_val}'")
                return {
                    "classification": "ACTION",
                    "intent_type": "whatsapp_send",
                    "plan": [{
                        "action": "whatsapp_send",
                        "contact": contact_val,
                        "message": message_val,
                        "recipient_type": rec_type,
                        "is_group": wa_parsed.get("is_group", False),
                    }],
                    "response": "On it.",
                    "required_resources": ["whatsapp", "DESKTOP_INPUT"]
                }
    except Exception:
        pass

    # 1.5 Ambiguous Message Action Fast-Path (requires contact clarification)
    if clean_text in (
        "send a message", "send message", "send whatsapp",
        "send a whatsapp message", "send whatsapp message",
        "send a text", "send text", "message someone"
    ):
        logger.info("[FastRouter] Ambiguous messaging request requiring contact clarification")
        return {
            "classification": "ACTION",
            "intent_type": "clarification_needed",
            "plan": [],
            "response": "Who would you like to message?",
            "question": "Who would you like to message?",
            "missing_slots": ["contact", "message"],
            "required_resources": ["whatsapp"]
        }

    # 2. Browser Open / Website Fast-Path (e.g. "open youtube", "open github", "open chrome settings")

    for site_key, site_url in BROWSER_SITES.items():
        if clean_text in (f"open {site_key}", f"launch {site_key}", f"go to {site_key}", f"visit {site_key}", f"open {site_key} too"):
            logger.info(f"[FastRouter] Matched browser URL '{site_url}' for key '{site_key}'")
            return {
                "classification": "ACTION",
                "intent_type": "browser_open",
                "plan": [{"action": "browser_open", "url": site_url}],
                "response": "On it.",
                "required_resources": ["chrome_window", "DESKTOP_INPUT", "NETWORK"]
            }

    # Match raw URLs e.g. "open https://..." or "open www...." or "navigate to abhibus.com"
    url_match = re.match(r"^(?:open|go to|visit|navigate to|browse to)\s+(https?://\S+|www\.\S+|[\w-]+\.(?:com|org|io|dev|net|edu|in|ai|co))\b", clean_text)
    if url_match:
        url_target = url_match.group(1)
        if not url_target.startswith("http"):
            url_target = "https://" + url_target
        logger.info(f"[FastRouter] Matched direct URL '{url_target}'")
        return {
            "classification": "ACTION",
            "intent_type": "browser_open",
            "plan": [{"action": "browser_open", "url": url_target}],
            "response": "On it.",
            "required_resources": ["chrome_window", "DESKTOP_INPUT", "NETWORK"]
        }

    # 2.2 Compound Browser Search (e.g. "open browser and search for quantum computing", "open chrome and search for X")
    m_browser_compound = re.match(
        r'^(?:open|launch|start)\s+(?:browser|chrome|google\s+chrome)\s+(?:and|then|\,)\s+search\s+(?:for\s+)?(.+)$',
        clean_text,
        re.IGNORECASE
    )
    if m_browser_compound:
        b_query = m_browser_compound.group(1).strip()
        logger.info(f"[FastRouter] Matched compound browser search for query='{b_query}'")
        encoded_q = b_query.replace(" ", "+")
        return {
            "classification": "ACTION",
            "intent_type": "browser_compound_search",
            "plan": [
                {"action": "open_app", "target": "chrome"},
                {"action": "browser_open", "url": f"https://www.google.com/search?q={encoded_q}"}
            ],
            "response": f"Searching for {b_query} in browser.",
            "required_resources": ["chrome_window", "DESKTOP_INPUT", "NETWORK"]
        }

    # 2.3 Explicit Web / Browser Search Fast-Path
    # Formulations: "search recent malayalam movies", "look up tech news", "find recent AI papers", "latest news on Mars", "google current stock price"
    m_direct_search = re.match(
        r'^(?:search(?:\s+(?:for|google\s+for|web\s+for|the\s+web\s+for|on\s+google\s+for))?|look\s*up|find\s+recent|latest\s+news(?:\s+(?:on|about|for))?|google)\s+(.+)$',
        clean_text,
        re.IGNORECASE
    )
    if m_direct_search:
        s_query = m_direct_search.group(1).strip()
        if s_query and not re.match(r'^(?:spotify|whatsapp|music|song)\b', s_query):
            logger.info(f"[FastRouter] Matched explicit web search for query='{s_query}'")
            encoded_q = s_query.replace(" ", "+")
            return {
                "classification": "ACTION",
                "intent_type": "browser_search",
                "plan": [
                    {"action": "open_app", "target": "chrome"},
                    {"action": "browser_search", "query": s_query, "url": f"https://www.google.com/search?q={encoded_q}"}
                ],
                "response": f"Searching for {s_query}.",
                "required_resources": ["chrome_window", "DESKTOP_INPUT", "NETWORK"]
            }

    # 2.4 Document / PDF Fast-Path
    # "open a pdf file", "open pdf file", "open pdf <filename>"
    m_pdf = re.match(
        r'^(?:open|launch|view|read)\s+(?:a\s+|the\s+)?pdf(?:\s+file)?(?:\s+(?:named|called)?\s*(.+))?$',
        clean_text,
        re.IGNORECASE
    )
    if m_pdf:
        filename = (m_pdf.group(1) or "").strip()
        if filename:
            logger.info(f"[FastRouter] Matched specific PDF open for '{filename}'")
            return {
                "classification": "ACTION",
                "intent_type": "open_file",
                "plan": [{"action": "open_file", "target": filename, "file_type": "pdf"}],
                "response": f"Opening PDF {filename}.",
                "required_resources": ["DESKTOP_INPUT"]
            }
        else:
            logger.info("[FastRouter] Matched PDF request without target filename -> clarification")
            return {
                "classification": "ACTION",
                "intent_type": "clarification_needed",
                "plan": [],
                "response": "Which PDF file would you like me to open?",
                "question": "Which PDF file would you like me to open?",
                "missing_slots": ["file_name"],
                "required_resources": ["DESKTOP_INPUT"]
            }

    # 2.5 Spotify Fast-Path & Playback Controls
    # AUTHORITATIVE PRECEDENCE RULE: Transport control MUST be checked BEFORE compound search/play.

    # 2.5.1 Transport Controls (pause, resume, next, previous)
    SPOTIFY_PAUSE_COMMANDS = {
        "pause", "pause spotify", "pause music", "pause the music", "stop music", "stop spotify",
    }
    SPOTIFY_RESUME_COMMANDS = {
        "play", "resume", "resume spotify", "resume music", "resume the music",
        "unpause", "unpause spotify",
    }
    SPOTIFY_GENERIC_MUSIC_COMMANDS = {
        "play some songs", "play music", "play some music",
        "put on some music", "put on music", "play something",
        "play a song", "play any song", "start music", "start playing music"
    }

    SPOTIFY_NEXT_COMMANDS = {
        "next", "next song", "next track",
        "play next", "play next song", "play next track",
        "skip", "skip song", "skip track", "next music",
    }
    SPOTIFY_PREV_COMMANDS = {
        "previous", "previous song", "previous track",
        "prev", "prev song", "prev track",
        "play previous", "play previous song", "play previous track",
        "go back a song", "previous music",
    }

    if clean_text in SPOTIFY_PAUSE_COMMANDS:
        logger.info("[FastRouter] Matched Spotify pause")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_pause",
            "plan": [{"action": "spotify_pause", "shortcut": "pause", "target": "spotify"}],
            "response": "Pausing Spotify.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    if clean_text in SPOTIFY_GENERIC_MUSIC_COMMANDS:
        logger.info(f"[FastRouter] Matched generic Spotify music playback for '{clean_text}'")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_generic_play",
            "plan": [
                {"action": "open_app", "target": "spotify"},
                {"action": "spotify_play", "generic": True, "target": "spotify"}
            ],
            "response": "Playing music on Spotify.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    if clean_text in SPOTIFY_RESUME_COMMANDS:
        logger.info("[FastRouter] Matched Spotify resume/play")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_resume",
            "plan": [{"action": "spotify_resume", "shortcut": "resume", "target": "spotify"}],
            "response": "Resuming Spotify.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    if clean_text in SPOTIFY_NEXT_COMMANDS:
        logger.info("[FastRouter] Matched Spotify next track")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_next",
            "plan": [{"action": "spotify_next", "shortcut": "next_track", "target": "spotify"}],
            "response": "Skipping to next track.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    if clean_text in SPOTIFY_PREV_COMMANDS:
        logger.info("[FastRouter] Matched Spotify previous track")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_prev",
            "plan": [{"action": "spotify_prev", "shortcut": "previous_track", "target": "spotify"}],
            "response": "Skipping to previous track.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    # 2.5.2 "play the first result" / "play result"
    if re.match(r'^play\s+(?:the\s+)?(?:first\s+)?result$', clean_text, re.IGNORECASE):
        logger.info("[FastRouter] Matched Spotify play first result")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_play",
            "plan": [
                {"action": "spotify_play", "target": "spotify"}
            ],
            "response": "Playing result.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    # 2.5.3 Spotify Generic & Compound Playback
    GENERIC_SPOTIFY_PLAY_PATTERNS = re.compile(
        r'^(?:(?:open|launch|start)\s+spotify\s+(?:and|then|\,)\s+)?'
        r'(?:play|listen\s+to)\s+(?:songs?|music|some\s+songs?|some\s+music)'
        r'(?:\s+(?:on|in)\s+spotify)?$',
        re.IGNORECASE
    )
    if GENERIC_SPOTIFY_PLAY_PATTERNS.match(clean_text):
        logger.info(f"[FastRouter] Matched generic Spotify music playback for '{clean_text}'")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_generic_play",
            "plan": [
                {"action": "open_app", "target": "spotify"},
                {"action": "spotify_play", "generic": True, "target": "spotify"}
            ],
            "response": "Playing music on Spotify.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    # Pattern A: "open/launch/start spotify and play/listen to <query>"
    m_spotify_compound = re.match(
        r'^(?:open|launch|start)\s+spotify\s+(?:and|then|\,)\s+(?:play|listen\s+to)\s+(.+)$',
        clean_text,
        re.IGNORECASE
    )
    # Pattern B: "play/listen to <query> on/in spotify"
    m_spotify_on = re.match(
        r'^(?:play|listen\s+to)\s+(.+?)\s+(?:on|in)\s+spotify$',
        clean_text,
        re.IGNORECASE
    )
    # Pattern C: "search (?:for\s+)?<query> on/in spotify and play"
    m_spotify_search_play = re.match(
        r'^search\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+spotify\s+(?:and|then)\s+play(?:\s+(?:it|the\s+first\s+result|first\s+result))?$',
        clean_text,
        re.IGNORECASE
    )
    # Pattern D: "play <query> songs" or "play songs by <query>" or "play the song <query>"
    m_spotify_music = re.match(
        r'^(?:play\s+songs?\s+by\s+(.+)|play\s+(.+?\s+songs?)|play\s+the\s+song\s+(.+))$',
        clean_text,
        re.IGNORECASE
    )
    # Pattern D2: Direct "play/listen to <query>" (e.g., "play yeshanagula", "play nee gundelona")
    m_spotify_direct = re.match(
        r'^(?:play|listen\s+to)\s+(.+)$',
        clean_text,
        re.IGNORECASE
    )

    SPOTIFY_QUERY_EXCLUSIONS = (
        "spotify", "music", "the music", "result", "the first result", "first result", "the result",
        "next", "next song", "next track", "play next", "play next song", "play next track",
        "previous", "previous song", "previous track", "play previous", "play previous song", "play previous track", "prev",
        "pause", "resume", "songs", "song", "some songs", "something", "some music", "a song", "any song", "tracks",
        "songs in spotify", "songs on spotify", "music in spotify", "music on spotify"
    )

    query = None
    if m_spotify_compound:
        cand = m_spotify_compound.group(1).strip()
        if cand.lower() not in SPOTIFY_QUERY_EXCLUSIONS:
            query = cand
    elif m_spotify_on:
        cand = m_spotify_on.group(1).strip()
        if cand.lower() not in SPOTIFY_QUERY_EXCLUSIONS:
            query = cand
    elif m_spotify_search_play:
        cand = m_spotify_search_play.group(1).strip()
        if cand.lower() not in SPOTIFY_QUERY_EXCLUSIONS:
            query = cand
    elif m_spotify_music:
        cand = (m_spotify_music.group(1) or m_spotify_music.group(2) or m_spotify_music.group(3)).strip()
        if cand.lower() not in SPOTIFY_QUERY_EXCLUSIONS:
            query = cand
    elif m_spotify_direct:
        cand = m_spotify_direct.group(1).strip()
        if cand.lower() not in SPOTIFY_QUERY_EXCLUSIONS:
            query = cand

    if query:
        clean_q = re.sub(r'^(?:the\s+)?(?:song\s+)?', '', query, flags=re.IGNORECASE).strip()
        if not clean_q:
            clean_q = query
        play_mode = "TRACK"
        try:
            from execution.drivers.spotify.matcher import parse_spotify_intent
            sp_intent = parse_spotify_intent(clean_text)
            if sp_intent.get("play_mode") and sp_intent["play_mode"] != "GENERIC":
                play_mode = sp_intent["play_mode"]
        except Exception:
            pass
        logger.info(f"[FastRouter] Matched compound Spotify playback for query='{clean_q}' (result_type={play_mode})")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_compound_play",
            "plan": [
                {"action": "open_app", "target": "spotify"},
                {"action": "spotify_search", "query": clean_q, "target": "spotify"},
                {"action": "spotify_play", "query": clean_q, "result_type": play_mode, "target": "spotify"}
            ],
            "response": f"Playing {clean_q} on Spotify.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    # 2.5.4 Pattern E: Spotify Search Only
    m_spotify_search = re.match(
        r'^(?:search\s+spotify\s+for\s+(.+)|search\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+spotify|search\s+spotify\s+(.+))$',
        clean_text,
        re.IGNORECASE
    )
    if m_spotify_search:
        q = (m_spotify_search.group(1) or m_spotify_search.group(2) or m_spotify_search.group(3) or "").strip()
        if q:
            logger.info(f"[FastRouter] Matched Spotify search for query='{q}'")
            return {
                "classification": "ACTION",
                "intent_type": "spotify_search",
                "plan": [
                    {"action": "open_app", "target": "spotify"},
                    {"action": "spotify_search", "query": q, "target": "spotify"}
                ],
                "response": f"Searching Spotify for {q}.",
                "required_resources": ["spotify", "DESKTOP_INPUT"]
            }

    # 3. Direct App Launch Fast-Path
    # Guard: do NOT match if text contains chaining connectors or extra action verbs
    has_chaining = any(conn in clean_text for conn in (" and ", " then ", " followed by "))
    has_extra_verbs = any(re.search(r'\b' + verb + r'\b', clean_text) for verb in ("play", "search", "send", "message", "run"))
    if not (has_chaining or has_extra_verbs):
        for app_name, phrases in OPEN_APPS.items():
            for phrase in phrases:
                if clean_text == phrase or clean_text.startswith(phrase + " "):
                    logger.info(f"[FastRouter] Matched app launch for '{app_name}'")
                    return {
                        "classification": "ACTION",
                        "intent_type": "open_app",
                        "plan": [{"action": "open_app", "target": app_name}],
                        "response": "On it.",
                        "required_resources": ["DESKTOP_INPUT"]
                    }

    # 4. System Action Fast-Path
    for action_key, phrases in SYSTEM_ACTIONS.items():
        for phrase in phrases:
            if phrase in clean_text:
                logger.info(f"[FastRouter] Matched system action '{action_key}'")
                return {
                    "classification": "ACTION",
                    "intent_type": "system_action",
                    "plan": [{"action": action_key}],
                    "response": "On it.",
                    "required_resources": ["DESKTOP_INPUT"]
                }

    # 4.8 Retry Command Fast-Path
    retry_phrases = ("retry", "try again", "retry that", "retry action", "please retry", "retry it")
    if clean_text in retry_phrases:
        logger.info(f"[FastRouter] Matched deterministic retry request: '{clean_text}'")
        return {
            "classification": "ACTION",
            "intent_type": "retry",
            "plan": [],
            "response": "",
            "required_resources": []
        }

    # 4.9 Generic Confirmation / Acknowledgement Fast-Path
    ack_words = {
        "ok", "okay", "fine", "yes", "yeah", "yep", "sure", "alright", "all",
        "right", "do", "it", "i'll", "ill", "i", "will", "go", "ahead",
        "proceed", "please", "sounds", "good", "affirmative", "correct", "thing"
    }
    clean_ack = re.sub(r'[,;]+', ' ', clean_text).strip()
    ack_tokens = [w.strip() for w in clean_ack.split() if w.strip()]
    if ack_tokens and all(tok in ack_words for tok in ack_tokens):
        logger.info(f"[FastRouter] Matched generic acknowledgement: '{clean_text}'")
        return {
            "classification": "CHAT",
            "intent_type": "acknowledgement",
            "plan": [],
            "response": "Understood.",
            "required_resources": []
        }

    # 5. Fast Chat Queries vs Complex Planning
    # Obvious greetings, conversational phrases, and questions without desktop manipulation are fast CHAT
    chat_patterns = [
        r"^(?:hi+|hello+|hey+|howdy|greetings|good\s+(?:morning|afternoon|evening|day|night)|how\s+are\s+you|what'?s\s+up|sup|who\s+are\s+you)\b",
        r"^(?:hi+|hello+|hey+)\s+sam\b",
        r"^sam\b",
        r"^(?:what is|what are|who is|who are|explain|tell me about|how does|why is|why are|what time|what day|what date|when is)\b",
        r"^(?:tell me a joke|give me a quote|thank you|thanks|nice to meet you|i don't know|never mind)\b"
    ]

    for pattern in chat_patterns:
        if re.search(pattern, clean_text):
            logger.info(f"[FastRouter] Matched standard CHAT pattern: '{clean_text}'")
            return {
                "classification": "CHAT",
                "intent_type": "chat_query",
                "plan": [],
                "response": "",
                "required_resources": []
            }

    # Fallback to general classification / LLM reasoning
    return {
        "classification": "COMPLEX",
        "intent_type": "llm_routed",
        "plan": [],
        "response": "",
        "required_resources": ["AI_REASONING", "DESKTOP_INPUT"]
    }
