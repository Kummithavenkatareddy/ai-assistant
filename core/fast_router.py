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
    "vscode": ["open vscode", "open visual studio code", "launch vscode", "open code"],
    "notepad": ["open notepad", "launch notepad"],
    "calculator": ["open calculator", "launch calculator"],
    "whatsapp": ["open whatsapp", "launch whatsapp", "start whatsapp"],
    "file_explorer": ["open explorer", "open file explorer", "open files"]
}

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

    clean_text = text.lower().strip().rstrip(".!?")

    # Strip optional wake phrase / addressing prefix if present with a command
    m_prefix = re.match(r'^(?:hey|hi|hello|ok|okay)?\s*sam[,:\s]+\s*', clean_text, re.IGNORECASE)
    if m_prefix:
        prefix_stripped = clean_text[m_prefix.end():].strip()
        if prefix_stripped:
            clean_text = prefix_stripped

    # Strip conversational transition prefixes (e.g. "now", "please", "then", "just", "so", "next")
    m_trans = re.match(r'^(?:now|please|then|just|so|next)[,:\s]+\s*', clean_text, re.IGNORECASE)
    if m_trans:
        trans_stripped = clean_text[m_trans.end():].strip()
        if trans_stripped:
            clean_text = trans_stripped

    # 1. WhatsApp Fast-Path
    try:
        from whatsapp.whatsapp_intent_parser import parse_whatsapp_intent
        wa_parsed = parse_whatsapp_intent(text)
        if wa_parsed and not wa_parsed.get("error"):
            contact_val = wa_parsed.get("contact", "")
            message_val = wa_parsed.get("message", "")
            logger.info(f"[FastRouter] Matched WhatsApp intent to '{contact_val}'")
            return {
                "classification": "ACTION",
                "intent_type": "whatsapp_send",
                "plan": [{
                    "action": "whatsapp_send",
                    "contact": contact_val,
                    "message": message_val,
                    "recipient_type": wa_parsed.get("recipient_type", "NAME")
                }],
                "response": "On it.",
                "required_resources": ["whatsapp", "DESKTOP_INPUT"]
            }
    except Exception:
        pass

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

    # Match raw URLs e.g. "open https://..." or "open www...."
    url_match = re.match(r"^(?:open|go to|visit)\s+(https?://\S+|www\.\S+|[\w-]+\.(?:com|org|io|dev|net|edu))\b", clean_text)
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

    # 2.5 Spotify Fast-Path & Compound Playback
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

    query = None
    if m_spotify_compound:
        query = m_spotify_compound.group(1).strip()
    elif m_spotify_on:
        query = m_spotify_on.group(1).strip()
    elif m_spotify_search_play:
        query = m_spotify_search_play.group(1).strip()
    elif m_spotify_music:
        query = (m_spotify_music.group(1) or m_spotify_music.group(2) or m_spotify_music.group(3)).strip()
    elif m_spotify_direct:
        cand = m_spotify_direct.group(1).strip()
        if cand.lower() not in ("spotify", "music", "the music", "result", "the first result", "first result", "the result"):
            query = cand

    if query:
        clean_q = re.sub(r'^(?:the\s+)?(?:song\s+)?', '', query, flags=re.IGNORECASE).strip()
        if not clean_q:
            clean_q = query
        logger.info(f"[FastRouter] Matched compound Spotify playback for query='{clean_q}'")
        return {
            "classification": "ACTION",
            "intent_type": "spotify_compound_play",
            "plan": [
                {"action": "open_app", "target": "spotify"},
                {"action": "spotify_search", "query": clean_q, "target": "spotify"},
                {"action": "spotify_play", "query": clean_q, "target": "spotify"}
            ],
            "response": f"Playing {clean_q} on Spotify.",
            "required_resources": ["spotify", "DESKTOP_INPUT"]
        }

    # Pattern E: "search spotify for <query>" or "search for <query> on spotify"
    m_spotify_search = re.match(
        r'^(?:search\s+spotify\s+for|search\s+for\s+(.+?)\s+on\s+spotify)\s*(.+)?$',
        clean_text,
        re.IGNORECASE
    )
    if m_spotify_search:
        q = (m_spotify_search.group(1) or m_spotify_search.group(2) or "").strip()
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

    # Pattern F: "play the first result" / "play result"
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

    # 3. Direct App Launch Fast-Path
    # Guard: do NOT match if text contains chaining connectors or extra action verbs
    has_chaining = any(conn in clean_text for conn in (" and ", " then ", " followed by ", ","))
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

    # 5. Fast Chat Queries vs Complex Planning
    # Obvious greetings, conversational phrases, and questions without desktop manipulation are fast CHAT
    chat_patterns = [
        r"^(?:hi+|hello+|hey+|howdy|greetings|good\s+(?:morning|afternoon|evening|day|night)|how\s+are\s+you|what'?s\s+up|sup|who\s+are\s+you)\b",
        r"^(?:hi+|hello+|hey+)\s+sam\b",
        r"^sam\b",
        r"^(?:what is|what are|who is|who are|explain|tell me about|how does|why is|why are)\b",
        r"^(?:tell me a joke|give me a quote|thank you|thanks|nice to meet you)\b"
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
