import os
import json

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(BASE_DIR, 'logs')
CONFIG_DIR = os.path.dirname(os.path.abspath(__file__))

# Whisper configuration
WHISPER_MODEL_SIZE = "base.en"

# App execution settings
CHROME_PATH = "start chrome"  # Windows default start command

def load_settings() -> dict:
    """Load settings from settings.json."""
    settings_path = os.path.join(CONFIG_DIR, "settings.json")
    with open(settings_path, "r") as f:
        return json.load(f)
