"""
ConfigManager: Authoritative service managing application configuration.

Coordinates:
- config/settings.json (user-facing runtime configuration)
- config/models_config.json (model/provider definitions)
- config/config_schema.json (validation rules and metadata)

Provides safe getters, setters, schema validation, and persistence for:
- Voice provider: LOCAL / SARVAM
- LLM provider: OPENROUTER / GEMINI / LOCAL
- Fallback order
- Model selection
- Wake-word settings
- Conversation timeout
- Other safe runtime settings
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, List, Optional, Tuple
import weakref

from contracts.timeouts import set_user_response_timeout_resolver
from logs.logger import logger


class ConfigManager:
    """Manages loading, validating, and persisting configuration files."""

    def __init__(
        self,
        config_dir: Optional[str] = None,
        *,
        register_global_timeout_resolver: bool = True,
    ) -> None:
        target_dir = config_dir or os.environ.get("SAM_CONFIG_DIR")
        if not target_dir and os.environ.get("SAM_DATA_DIR"):
            target_dir = os.path.join(os.environ["SAM_DATA_DIR"], "config")
        default_dir = os.path.abspath("config")
        self.config_dir = os.path.abspath(target_dir or default_dir)

        # Seed initial config files from default template if custom dir does not have them
        if self.config_dir != default_dir and os.path.exists(default_dir):
            try:
                os.makedirs(self.config_dir, exist_ok=True)
                import shutil
                for f in ("settings.json", "models_config.json", "config_schema.json", "apps.json"):
                    src = os.path.join(default_dir, f)
                    dst = os.path.join(self.config_dir, f)
                    if os.path.exists(src) and not os.path.exists(dst):
                        shutil.copy2(src, dst)
            except Exception as seed_err:
                logger.debug(f"[ConfigManager] Notice seeding config: {seed_err}")

        self.settings_path = os.path.join(self.config_dir, "settings.json")
        self.models_config_path = os.path.join(self.config_dir, "models_config.json")
        self.schema_path = os.path.join(self.config_dir, "config_schema.json")
        self.apps_path = os.path.join(self.config_dir, "apps.json")
        self._lock = threading.RLock()

        self.settings: Dict[str, Any] = self._load(self.settings_path)
        self.models_config: Dict[str, Any] = self._load(self.models_config_path)
        self.schema: Dict[str, Any] = self._load(self.schema_path)
        self.apps: Dict[str, Any] = self._load(self.apps_path)
        if register_global_timeout_resolver:
            self.register_timeout_resolver()

    def get_user_response_timeout_seconds(self) -> Optional[float]:
        """Returns configured tasks.user_response_timeout_seconds if present and numeric."""
        with self._lock:
            val = (self.settings or {}).get("tasks", {}).get("user_response_timeout_seconds")
            if val is None:
                return None
            return float(val)

    def register_timeout_resolver(self) -> None:
        """Registers a weak reference resolver with contracts.timeouts without creating a reverse dependency."""
        self_ref = weakref.ref(self)

        def _resolve() -> Optional[float]:
            inst = self_ref()
            if inst is None:
                return None
            return inst.get_user_response_timeout_seconds()

        set_user_response_timeout_resolver(_resolve)

    def _load(self, path: str) -> Dict[str, Any]:
        if not os.path.exists(path):
            logger.warning(f"[ConfigManager] File not found: '{path}', using default empty dict.")
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.error(f"[ConfigManager] Failed to load config '{path}': {exc}")
            return {}

    def _save(self, path: str, data: Dict[str, Any]) -> bool:
        with self._lock:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
                logger.info(f"[ConfigManager] Successfully saved config to '{path}'")
                return True
            except Exception as exc:
                logger.error(f"[ConfigManager] Failed to save config '{path}': {exc}")
                return False

    def reload(self) -> None:
        """Reloads all configurations from disk."""
        with self._lock:
            self.settings = self._load(self.settings_path)
            self.models_config = self._load(self.models_config_path)
            self.schema = self._load(self.schema_path)
            self.apps = self._load(self.apps_path)
            logger.info("[ConfigManager] Reloaded configuration files from disk.")

    def save_settings(self) -> bool:
        """Validates and persists settings.json to disk."""
        with self._lock:
            is_valid, errors = self.validate_settings(self.settings)
            if not is_valid:
                logger.error(f"[ConfigManager] Cannot save invalid settings: {errors}")
                return False
            return self._save(self.settings_path, self.settings)

    def save_models_config(self) -> bool:
        """Persists models_config.json to disk."""
        with self._lock:
            return self._save(self.models_config_path, self.models_config)

    def save_apps(self) -> bool:
        """Persists apps.json to disk."""
        with self._lock:
            return self._save(self.apps_path, self.apps)

    # ── Schema Validation ─────────────────────────────────────────────────────

    def validate_settings(self, cfg: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
        """
        Validates settings dictionary against constraints.
        Returns (is_valid: bool, error_messages: List[str]).
        """
        target = cfg if cfg is not None else self.settings
        errors: List[str] = []

        # 1. Voice Provider Validation
        voice_cfg = target.get("voice", {})
        voice_prov = str(voice_cfg.get("provider", "LOCAL")).strip().upper()
        if voice_prov not in ("LOCAL", "SARVAM", "GEMINI"):
            errors.append(f"Invalid voice provider '{voice_prov}'. Must be 'LOCAL' or 'SARVAM'.")

        # 2. LLM Provider Validation
        llm_cfg = target.get("llm", {})
        llm_prov = str(llm_cfg.get("provider", llm_cfg.get("mode", "LOCAL"))).strip().upper()
        VALID_LLM_PROVIDERS = ("LOCAL", "LOCAL_1", "LOCAL_2", "OPENROUTER", "GEMINI", "OPENAI", "CLOUD")
        if llm_prov not in VALID_LLM_PROVIDERS:
            errors.append(f"Invalid LLM provider '{llm_prov}'. Must be one of {VALID_LLM_PROVIDERS}.")

        # Fallback Order Validation
        fallback_order = llm_cfg.get("fallback_order", [])
        if not isinstance(fallback_order, list):
            errors.append("llm.fallback_order must be a list.")
        else:
            for item in fallback_order:
                if str(item).strip().upper() not in VALID_LLM_PROVIDERS:
                    errors.append(f"Invalid fallback order entry '{item}'.")

        # 3. Wake Words Validation
        ww_cfg = target.get("wake_words", {})
        if "wake_threshold" in ww_cfg:
            try:
                thresh = float(ww_cfg["wake_threshold"])
                if not (0.0 <= thresh <= 1.0):
                    errors.append(f"wake_words.wake_threshold must be between 0.0 and 1.0, got {thresh}.")
            except (ValueError, TypeError):
                errors.append("wake_words.wake_threshold must be a valid number.")

        if "conversation_mode_timeout" in ww_cfg:
            try:
                timeout = float(ww_cfg["conversation_mode_timeout"])
                if timeout <= 0.0:
                    errors.append(f"wake_words.conversation_mode_timeout must be positive, got {timeout}.")
            except (ValueError, TypeError):
                errors.append("wake_words.conversation_mode_timeout must be a valid number.")

        return len(errors) == 0, errors

    # ── Voice Provider Settings ───────────────────────────────────────────────

    def get_voice_provider(self) -> str:
        """Returns active voice provider ('LOCAL' or 'SARVAM')."""
        with self._lock:
            v_cfg = self.settings.get("voice", {})
            prov = str(v_cfg.get("provider", v_cfg.get("pipeline", "LOCAL"))).strip().upper()
            if prov == "CLOUD":
                return "SARVAM"
            return prov if prov in ("LOCAL", "SARVAM") else "LOCAL"

    def set_voice_provider(self, provider: str) -> bool:
        """Updates voice provider ('LOCAL' or 'SARVAM') and persists to disk."""
        p_up = str(provider).strip().upper()
        if p_up not in ("LOCAL", "SARVAM", "GEMINI"):
            logger.error(f"[ConfigManager] Unsupported voice provider '{provider}'. Must be 'LOCAL' or 'SARVAM'.")
            return False

        with self._lock:
            if "voice" not in self.settings:
                self.settings["voice"] = {}
            self.settings["voice"]["provider"] = p_up
            self.settings["voice"]["pipeline"] = "LOCAL" if p_up == "LOCAL" else "CLOUD"
            self.settings["voice"]["engine"] = p_up
            self.settings["voice"]["mode"] = p_up

            # Sync environment variables for active process
            os.environ["SAM_VOICE_PROVIDER"] = p_up
            os.environ["SAM_VOICE_PIPELINE"] = self.settings["voice"]["pipeline"]
            os.environ["SAM_VOICE_MODE"] = p_up

            return self.save_settings()

    # ── LLM Provider Settings ─────────────────────────────────────────────────

    def get_llm_provider(self) -> str:
        """Returns active LLM provider ('OPENROUTER', 'GEMINI', or 'LOCAL')."""
        with self._lock:
            l_cfg = self.settings.get("llm", {})
            prov = str(l_cfg.get("provider", l_cfg.get("mode", "LOCAL"))).strip().upper()
            if prov == "CLOUD":
                return "OPENROUTER"
            return prov if prov in ("LOCAL", "OPENROUTER", "GEMINI") else "LOCAL"

    def set_llm_provider(self, provider: str) -> bool:
        """Updates LLM provider ('OPENROUTER', 'GEMINI', or 'LOCAL') and persists to disk."""
        p_up = str(provider).strip().upper()
        if p_up == "CLOUD":
            p_up = "OPENROUTER"

        if p_up not in ("LOCAL", "OPENROUTER", "GEMINI"):
            logger.error(f"[ConfigManager] Unsupported LLM provider '{provider}'. Must be 'OPENROUTER', 'GEMINI', or 'LOCAL'.")
            return False

        with self._lock:
            if "llm" not in self.settings:
                self.settings["llm"] = {}
            self.settings["llm"]["provider"] = p_up
            self.settings["llm"]["mode"] = "LOCAL" if p_up == "LOCAL" else "CLOUD"
            self.settings["llm"]["engine"] = p_up

            # Sync active model for the newly selected provider if not set
            current_model = self.settings["llm"].get("model")
            avail = self.get_available_models(p_up)
            if not current_model or current_model not in avail:
                if avail:
                    self.settings["llm"]["model"] = avail[0]

            # Sync environment variables for active process
            os.environ["SAM_LLM_PROVIDER"] = p_up
            os.environ["SAM_LLM_MODE"] = self.settings["llm"]["mode"]

            return self.save_settings()

    # ── Fallback Order Settings ───────────────────────────────────────────────

    def get_fallback_order(self) -> List[str]:
        """Returns ordered list of fallback providers."""
        with self._lock:
            fb = self.settings.get("llm", {}).get("fallback_order")
            if isinstance(fb, list) and fb:
                return [str(item).strip().upper() for item in fb]
            return ["OPENROUTER", "GEMINI"]

    def set_fallback_order(self, order: List[str]) -> bool:
        """Updates fallback order and persists to disk."""
        cleaned = [str(x).strip().upper() for x in order if str(x).strip().upper() in ("LOCAL", "LOCAL_1", "LOCAL_2", "OPENROUTER", "GEMINI", "OPENAI")]
        if not cleaned:
            logger.error("[ConfigManager] Fallback order cannot be empty.")
            return False

        with self._lock:
            if "llm" not in self.settings:
                self.settings["llm"] = {}
            self.settings["llm"]["fallback_order"] = cleaned
            return self.save_settings()

    # ── Model Selection Settings ──────────────────────────────────────────────

    def get_selected_model(self, provider: Optional[str] = None) -> str:
        """Returns selected model ID for active or specified provider."""
        prov = (provider or self.get_llm_provider()).strip().upper()
        with self._lock:
            l_cfg = self.settings.get("llm", {})
            if provider is None and "model" in l_cfg:
                return str(l_cfg["model"])

            # Look up default model from models_config.json
            p_info = self.models_config.get("providers", {}).get(prov, {})
            if "default_model" in p_info:
                return str(p_info["default_model"])
            avail = self.get_available_models(prov)
            return avail[0] if avail else "default"

    def set_selected_model(self, model: str, provider: Optional[str] = None) -> bool:
        """Updates selected model for active LLM provider and persists to disk."""
        clean_model = str(model).strip()
        if not clean_model:
            return False

        with self._lock:
            if "llm" not in self.settings:
                self.settings["llm"] = {}
            self.settings["llm"]["model"] = clean_model
            return self.save_settings()

    def get_available_models(self, provider: Optional[str] = None) -> List[str]:
        """Returns list of available model IDs for the given provider."""
        prov = (provider or self.get_llm_provider()).strip().upper()
        with self._lock:
            p_info = self.models_config.get("providers", {}).get(prov, {})
            if "available_models" in p_info:
                return list(p_info["available_models"])

            # Fallback defaults per provider
            if prov == "LOCAL":
                return ["Qwen3-1.7B-int4-ov", "Qwen2.5-VL-7B-int4"]
            elif prov == "OPENROUTER":
                return [
                    "deepseek/deepseek-r1:free",
                    "meta-llama/llama-3.3-70b-instruct:free",
                    "google/gemini-2.0-flash-exp:free",
                    "qwen/qwen-2.5-coder-32b-instruct:free",
                ]
            elif prov == "GEMINI":
                return [
                    "gemini-2.5-flash",
                    "gemini-2.0-flash",
                    "gemini-2.0-pro-exp",
                    "gemini-2.5-flash-native-audio-latest",
                ]
            elif prov == "SARVAM":
                return ["saaras:v1"]
            return []

    # ── Wake-Word Settings ────────────────────────────────────────────────────

    def get_wakeword_settings(self) -> Dict[str, Any]:
        """Returns wake-word configuration dictionary."""
        with self._lock:
            return dict(self.settings.get("wake_words", {}))

    def set_wakeword_settings(
        self,
        phrase: Optional[str] = None,
        threshold: Optional[float] = None,
        response_text: Optional[str] = None,
        response_enabled: Optional[bool] = None,
    ) -> bool:
        """Updates wake-word parameters and persists to disk."""
        with self._lock:
            if "wake_words" not in self.settings:
                self.settings["wake_words"] = {}
            ww = self.settings["wake_words"]

            if phrase is not None:
                ww["phrase"] = str(phrase).strip()
            if threshold is not None:
                t = float(threshold)
                if not (0.0 <= t <= 1.0):
                    logger.error(f"[ConfigManager] Invalid threshold {t}. Must be between 0.0 and 1.0.")
                    return False
                ww["wake_threshold"] = t
                if "models" in ww and "hey_sam" in ww["models"]:
                    ww["models"]["hey_sam"]["threshold"] = t
            if response_text is not None:
                ww["wake_response_text"] = str(response_text).strip()
            if response_enabled is not None:
                ww["wake_response_enabled"] = bool(response_enabled)

            return self.save_settings()

    # ── Conversation Timeout Settings ─────────────────────────────────────────

    def get_conversation_timeout(self) -> float:
        """Returns conversation mode inactivity timeout in seconds."""
        with self._lock:
            ww = self.settings.get("wake_words", {})
            return float(ww.get("conversation_mode_timeout", 10.0))

    def set_conversation_timeout(self, timeout: float) -> bool:
        """Sets conversation mode inactivity timeout and persists to disk."""
        try:
            t = float(timeout)
            if t <= 0.0:
                logger.error(f"[ConfigManager] Timeout must be positive, got {t}.")
                return False
        except (ValueError, TypeError):
            return False

        with self._lock:
            if "wake_words" not in self.settings:
                self.settings["wake_words"] = {}
            self.settings["wake_words"]["conversation_mode_timeout"] = t
            return self.save_settings()

    # ── Bulk Safe Runtime Settings ────────────────────────────────────────────

    def get_safe_runtime_settings(self) -> Dict[str, Any]:
        """Returns a snapshot of all user-facing supported runtime settings."""
        with self._lock:
            return {
                "voice_provider": self.get_voice_provider(),
                "llm_provider": self.get_llm_provider(),
                "fallback_order": self.get_fallback_order(),
                "selected_model": self.get_selected_model(),
                "available_models": self.get_available_models(),
                "wake_phrase": self.settings.get("wake_words", {}).get("phrase", "hey sam"),
                "wake_threshold": self.settings.get("wake_words", {}).get("wake_threshold", 0.5),
                "wake_response_text": self.settings.get("wake_words", {}).get("wake_response_text", "Yes?"),
                "wake_response_enabled": self.settings.get("wake_words", {}).get("wake_response_enabled", True),
                "conversation_timeout": self.get_conversation_timeout(),
                "tts_speed": self.settings.get("tts", {}).get("speed", 1.0),
                "tts_voice": self.settings.get("tts", {}).get("voice", "af_heart"),
                "stt_provider": self.settings.get("stt", {}).get("provider", "faster_whisper"),
                "stt_model": self.settings.get("stt", {}).get("model", "base.en"),
                "stt_beam_size": self.settings.get("stt", {}).get("beam_size", 2),
            }

    def update_safe_runtime_settings(self, updates: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Applies a dictionary of safe runtime setting updates."""
        errors: List[str] = []

        if "voice_provider" in updates:
            if not self.set_voice_provider(updates["voice_provider"]):
                errors.append(f"Failed to update voice_provider to '{updates['voice_provider']}'.")

        if "llm_provider" in updates:
            if not self.set_llm_provider(updates["llm_provider"]):
                errors.append(f"Failed to update llm_provider to '{updates['llm_provider']}'.")

        if "fallback_order" in updates:
            if not self.set_fallback_order(updates["fallback_order"]):
                errors.append("Failed to update fallback_order.")

        if "selected_model" in updates:
            if not self.set_selected_model(updates["selected_model"]):
                errors.append(f"Failed to update selected_model to '{updates['selected_model']}'.")

        ww_updates = {}
        if "wake_phrase" in updates:
            ww_updates["phrase"] = updates["wake_phrase"]
        if "wake_threshold" in updates:
            ww_updates["threshold"] = updates["wake_threshold"]
        if "wake_response_text" in updates:
            ww_updates["response_text"] = updates["wake_response_text"]
        if "wake_response_enabled" in updates:
            ww_updates["response_enabled"] = updates["wake_response_enabled"]
        if ww_updates:
            if not self.set_wakeword_settings(**ww_updates):
                errors.append("Failed to update wake-word settings.")

        if "conversation_timeout" in updates:
            if not self.set_conversation_timeout(updates["conversation_timeout"]):
                errors.append(f"Failed to update conversation_timeout to '{updates['conversation_timeout']}'.")

        if "tts_speed" in updates:
            try:
                spd = float(updates["tts_speed"])
                if 0.5 <= spd <= 2.0:
                    with self._lock:
                        if "tts" not in self.settings:
                            self.settings["tts"] = {}
                        self.settings["tts"]["speed"] = spd
                        self.save_settings()
                else:
                    errors.append(f"TTS speed must be between 0.5 and 2.0, got {spd}.")
            except Exception as exc:
                errors.append(f"Invalid tts_speed: {exc}")

        if "stt_model" in updates:
            clean_m = str(updates["stt_model"]).strip()
            if clean_m:
                with self._lock:
                    if "stt" not in self.settings:
                        self.settings["stt"] = {}
                    self.settings["stt"]["model"] = clean_m
                    self.save_settings()

        if "stt_provider" in updates:
            clean_p = str(updates["stt_provider"]).strip()
            if clean_p:
                with self._lock:
                    if "stt" not in self.settings:
                        self.settings["stt"] = {}
                    self.settings["stt"]["provider"] = clean_p
                    self.save_settings()

        if "stt_beam_size" in updates:
            try:
                bs = int(updates["stt_beam_size"])
                if 1 <= bs <= 5:
                    with self._lock:
                        if "stt" not in self.settings:
                            self.settings["stt"] = {}
                        self.settings["stt"]["beam_size"] = bs
                        self.save_settings()
            except Exception as exc:
                errors.append(f"Invalid stt_beam_size: {exc}")

        return len(errors) == 0, errors


_global_config_manager: Optional[ConfigManager] = None
_cm_lock = threading.Lock()


def get_config_manager(config_dir: str = "config") -> ConfigManager:
    """Returns singleton ConfigManager instance."""
    global _global_config_manager
    if _global_config_manager is None:
        with _cm_lock:
            if _global_config_manager is None:
                _global_config_manager = ConfigManager(config_dir=config_dir)
    return _global_config_manager


def set_config_manager(manager: Optional[ConfigManager]) -> None:
    """Binds or clears the singleton ConfigManager (used by bootstrap & test isolation)."""
    global _global_config_manager
    with _cm_lock:
        _global_config_manager = manager
