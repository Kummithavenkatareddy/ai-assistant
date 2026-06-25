import time
from logs.logger import logger

# Mappings for direct local app launching commands
OPEN_APPS = {
    "chrome": ["open chrome", "launch chrome", "start chrome"],
    "spotify": ["open spotify", "launch spotify", "start spotify", "play spotify"],
    "vscode": ["open vscode", "open visual studio code"],
    "notepad": ["open notepad"],
    "calculator": ["open calculator"],
    "whatsapp": ["open whatsapp", "launch whatsapp", "start whatsapp"]
}

# Mappings for system action controls
SYSTEM_ACTIONS = {
    "volume_up": ["volume up", "increase volume", "louder", "turn it up"],
    "volume_down": ["volume down", "decrease volume", "softer", "turn it down", "quieter"],
    "mute": ["mute", "silence", "turn off sound"],
    "unmute": ["unmute", "turn on sound"],
    "close_window": ["close window", "close current window", "close this window", "close the window"],
    "lock_screen": ["lock screen", "lock computer", "lock pc", "lock windows"]
}

def route_intent(text: str) -> dict | None:
    """
    Evaluates the input text against direct matching rules to execute commands
    locally and bypass LLM querying entirely.
    
    Args:
        text: Transcribed voice command from the user.
        
    Returns:
        dict representation of the matched intent, or None if no match is found.
    """
    if not text or not text.strip():
        return None

    text_lower = text.lower().strip()

    # 1. APP OPEN COMMANDS
    for app, phrases in OPEN_APPS.items():
        for phrase in phrases:
            if phrase in text_lower:
                intent = {
                    "type": "OPEN_APP",
                    "app": app,
                    "confidence": 1.0
                }
                logger.info(f"[IntentRouter] Matched: OPEN_APP → {app}")
                return intent

    # 2. SYSTEM COMMANDS
    for action, phrases in SYSTEM_ACTIONS.items():
        for phrase in phrases:
            if phrase in text_lower:
                intent = {
                    "type": "SYSTEM_ACTION",
                    "action": action
                }
                logger.info(f"[IntentRouter] Matched: SYSTEM_ACTION → {action}")
                return intent

    # 3. FALLBACK CASE
    return None
