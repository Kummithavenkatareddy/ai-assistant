import os
import json

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(BASE_DIR, 'logs')
CONFIG_DIR = os.path.dirname(os.path.abspath(__file__))

# Whisper & STT configuration
WHISPER_MODEL_SIZE = os.getenv("STT_MODEL_SIZE", "tiny.en")
STT_PROVIDER = os.getenv("STT_PROVIDER", "faster_whisper")

# TTS configuration
TTS_PROVIDER = os.getenv("TTS_PROVIDER", "kokoro")
TTS_VOICE = os.getenv("TTS_VOICE", "af_heart")

# Assistant identity
ASSISTANT_NAME = "Sam"
WAKE_PHRASE = "hey sam"

# App execution settings
CHROME_PATH = "start chrome"  # Windows default start command

def load_settings() -> dict:
    """Load settings from settings.json."""
    settings_path = os.path.join(CONFIG_DIR, "settings.json")
    if os.path.exists(settings_path):
        with open(settings_path, "r") as f:
            return json.load(f)
    return {}
