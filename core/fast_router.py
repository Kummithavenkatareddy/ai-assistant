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

    # 3. Direct App Launch Fast-Path
    for app_name, phrases in OPEN_APPS.items():
        for phrase in phrases:
            if phrase in clean_text:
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
