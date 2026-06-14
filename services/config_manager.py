import json
import os
from typing import Any, Dict

from logs.logger import logger

class ConfigManager:
    """Manages loading and saving configuration files."""
    
    def __init__(self, config_dir: str) -> None:
        self.config_dir = config_dir
        self.settings_path = os.path.join(config_dir, "settings.json")
        self.apps_path = os.path.join(config_dir, "apps.json")
        
        self.settings = self._load(self.settings_path)
        self.apps = self._load(self.apps_path)

    def _load(self, path: str) -> Dict[str, Any]:
        if not os.path.exists(path):
            logger.warning(f"Config file not found: {path}, using empty dict.")
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.error(f"Failed to load config {path}: {exc}")
            return {}

    def save_settings(self) -> bool:
        return self._save(self.settings_path, self.settings)

    def save_apps(self) -> bool:
        return self._save(self.apps_path, self.apps)

    def _save(self, path: str, data: Dict[str, Any]) -> bool:
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            logger.info(f"Config saved: {path}")
            return True
        except Exception as exc:
            logger.error(f"Failed to save config {path}: {exc}")
            return False
