"""
Local Model Engine — Endpoint Client Adapter.

Refactored to eliminate in-process OpenVINO model weights and GPU allocations.
Connects directly to the external local-ai HTTP inference endpoint.
Preserves 100% backward-compatible interfaces (clean_thinking_tags, parse_robust_json,
FastLocalRuntime, HeavyLocalRuntime, LocalModelEngine).
"""

from __future__ import annotations

import json
import os
import re
import time
import threading
from enum import Enum
from typing import Any, Dict, Optional, Union, List

from logs.logger import logger
from core.exceptions import LocalInferenceError
from config.settings import get_local_llm_endpoint, get_local_llm_model

FAST_MODEL_NAME = "Qwen3-1.7B-int4-ov"
HEAVY_MODEL_NAME = "Qwen2.5-VL-7B-int4"
MODEL_NAME = HEAVY_MODEL_NAME

# Backward compatibility stubs for legacy tests that mock in-process imports
def _import_torch():
    return None

def _import_transformers():
    return None, None, None

def _import_openvino_genai():
    return None, None



class LocalModelEngineState(str, Enum):
    IDLE = "IDLE"
    LOADING = "LOADING"
    READY = "READY"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"


def clean_thinking_tags(text: str) -> str:
    """Removes <think>...</think> blocks from Qwen3 / reasoning model outputs."""
    if not text:
        return ""
    if "</think>" in text:
        after_think = text.split("</think>")[-1].strip()
        if after_think:
            return after_think
    cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", text).strip()
    return cleaned if cleaned else text.strip()


def parse_robust_json(text: str):
    """
    Robust multi-tier JSON extractor:
    1. Direct JSON parse
    2. Extract ```json ... ``` blocks
    3. Extract outermost array [...] or object {...}
    4. Regex key-value extraction fallback for action plans
    """
    if not text:
        return None
    text = clean_thinking_tags(text.strip())
    # 1. Direct JSON parse
    try:
        return json.loads(text)
    except Exception:
        pass
    # 2. Extract ```json ... ``` blocks
    match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', text)
    if match:
        try:
            return json.loads(match.group(1).strip())
        except Exception:
            pass
    # 3. Extract outermost array [...] or object {...}
    match = re.search(r'(\[[\s\S]*\]|\{[\s\S]*\})', text)
    if match:
        try:
            return json.loads(match.group(1).strip())
        except Exception:
            pass
    # 4. Regex key-value extraction fallback for action plans
    actions = re.findall(r'\{\s*"action":\s*"([^"]+)",\s*"(target|url|message|text|contact)":\s*"([^"]+)"\s*\}', text)
    if actions:
        return [{"action": a[0], a[1]: a[2]} for a in actions]
    return None


def extract_json_from_vl(output_text: str):
    parsed = parse_robust_json(output_text)
    if parsed is not None:
        return parsed
    boxes = re.findall(r'\((\d+),(\d+),(\d+),(\d+)\)', str(output_text or ""))
    if boxes:
        return [{"box_2d": [int(b[0]), int(b[1]), int(b[2]), int(b[3])]} for b in boxes]
    return None


_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "models_config.json",
)


def _load_config() -> Dict[str, Any]:
    """Reads and validates config/models_config.json."""
    if os.path.exists(_CONFIG_PATH):
        try:
            with open(_CONFIG_PATH, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception as exc:
            logger.warning(f"[LocalModelEngine] Config read warning: {exc}")

    return {
        "fast_local": {
            "model": FAST_MODEL_NAME,
            "endpoint": "http://127.0.0.1:8000/v1",
            "max_new_tokens": 512,
        },
        "heavy_local": {
            "model": HEAVY_MODEL_NAME,
            "endpoint": "http://127.0.0.1:8000/v1",
            "max_new_tokens": 1024,
        },
        "fallback_enabled": True,
    }


# ── Fast Local Client Delegate ──────────────────────────────────────────────

class FastLocalRuntime:
    """
    Lightweight client for external Fast Local model (Qwen3-1.7B-int4-ov).
    Communicates via external local-ai HTTP endpoint.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = config or _load_config()
        fast_cfg = cfg.get("fast_local", {})
        self.model_name = fast_cfg.get("model", FAST_MODEL_NAME)
        self.endpoint = fast_cfg.get("endpoint") or get_local_llm_endpoint()
        self._state = LocalModelEngineState.READY
        self._is_available = True
        self._lock = threading.Lock()

    @property
    def state(self) -> LocalModelEngineState:
        return self._state

    @property
    def is_available(self) -> bool:
        return self._is_available

    @property
    def is_loaded(self) -> bool:
        return True

    def load_and_warmup(self) -> None:
        """Endpoint-based runtime does not load local weights."""
        self._state = LocalModelEngineState.READY
        self._is_available = True

    def generate(self, prompt: str, system_prompt: str = "") -> str:
        from providers.llm.factory import get_provider
        try:
            prov = get_provider("local")
            res = prov.chat(
                prompt=prompt,
                system_instruction=system_prompt,
                model=self.model_name,
                temperature=0.1,
            )
            return res.get("text", "")
        except Exception as exc:
            logger.warning(f"[FastLocalRuntime] Endpoint generation failed: {exc}")
            raise LocalInferenceError(f"Fast local inference failed: {exc}") from exc


# ── Heavy Local Client Delegate ─────────────────────────────────────────────

class HeavyLocalRuntime:
    """
    Lightweight client for external Heavy Local model (Qwen2.5-VL-7B-int4).
    Communicates via external local-ai HTTP endpoint.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = config or _load_config()
        heavy_cfg = cfg.get("heavy_local", {})
        self.model_name = heavy_cfg.get("model", HEAVY_MODEL_NAME)
        self.endpoint = heavy_cfg.get("endpoint") or get_local_llm_endpoint()
        self.device = "ENDPOINT"
        self._state = LocalModelEngineState.READY
        self._is_available = True
        self.vision_pipeline = None
        self.text_pipeline = None
        self._lock = threading.Lock()

    @property
    def state(self) -> LocalModelEngineState:
        return self._state

    @property
    def is_available(self) -> bool:
        return self._is_available

    @property
    def is_loaded(self) -> bool:
        return True

    def load_models(self) -> None:
        """Endpoint-based runtime does not load local weights."""
        self._state = LocalModelEngineState.READY
        self._is_available = True

    def generate_plan(self, prompt: str, system_prompt: str = "") -> str:
        from providers.llm.factory import get_provider
        try:
            prov = get_provider("local")
            res = prov.chat(
                prompt=prompt,
                system_instruction=system_prompt,
                model=self.model_name,
                temperature=0.1,
            )
            return res.get("text", "")
        except Exception as exc:
            logger.warning(f"[HeavyLocalRuntime] Endpoint plan generation failed: {exc}")
            raise LocalInferenceError(f"Heavy local plan failed: {exc}") from exc

    def analyze_image(self, image: Any, prompt: str) -> Dict[str, Any]:
        from providers.llm.factory import get_provider
        try:
            prov = get_provider("local")
            res = prov.vision(prompt=prompt, image_data=image, model=self.model_name)
            raw_text = res.get("text", "")
            parsed = parse_robust_json(raw_text)
            if parsed is not None and isinstance(parsed, dict):
                return parsed
            return {"raw": raw_text, "summary": raw_text}
        except Exception as exc:
            logger.warning(f"[HeavyLocalRuntime] Endpoint vision failed: {exc}")
            raise LocalInferenceError(f"Heavy local vision failed: {exc}") from exc

    def ground_screenshot(self, image: Any, instruction: str) -> List[Dict[str, Any]]:
        res_dict = self.analyze_image(image, instruction)
        return res_dict.get("visible_elements", [])


# ── Composite LocalModelEngine ──────────────────────────────────────────────

class LocalModelEngine:
    """
    Unified Local Model Gateway communicating with external local-ai endpoints.
    Eliminates in-process OpenVINO and model weights from the Sam repository.
    """

    _instance: Optional["LocalModelEngine"] = None

    def __init__(self):
        self._config = _load_config()
        self.fast_runtime = FastLocalRuntime(self._config)
        self.heavy_runtime = HeavyLocalRuntime(self._config)
        self._fallback_enabled: bool = True
        self._lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> "LocalModelEngine":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @property
    def state(self) -> LocalModelEngineState:
        return self.fast_runtime.state

    @property
    def profile_name(self) -> str:
        return self.heavy_runtime.model_name

    @property
    def profile_type(self) -> str:
        return "unified"

    @property
    def device(self) -> str:
        return "ENDPOINT"

    @property
    def is_loaded(self) -> bool:
        return True

    @property
    def is_available(self) -> bool:
        return self.fast_runtime.is_available or self.heavy_runtime.is_available

    @property
    def is_fast_available(self) -> bool:
        return self.fast_runtime.is_available

    def get_status(self) -> Dict[str, Any]:
        return {
            "fast_local": {"loaded": self.is_loaded, "state": self.state.value if isinstance(self.state, LocalModelEngineState) else str(self.state)},
            "heavy_local": {"loaded": self.is_loaded, "state": self.state.value if isinstance(self.state, LocalModelEngineState) else str(self.state)},
            "profile": self.profile_name,
            "type": self.profile_type,
            "device": self.device,
            "loaded": self.is_loaded,
            "state": self.state.value if isinstance(self.state, LocalModelEngineState) else str(self.state),
            "fallback_enabled": self._fallback_enabled,
        }

    def generate_fast(self, prompt: str, system_prompt: str = "") -> str:
        with self._lock:
            return self.fast_runtime.generate(prompt, system_prompt)

    def generate_plan(self, prompt: str, system_prompt: str = "") -> str:
        with self._lock:
            return self.heavy_runtime.generate_plan(prompt, system_prompt)

    def generate_text(self, prompt: str, system_prompt: str = "", **kwargs) -> str:
        return self.generate_fast(prompt, system_prompt)

    def analyze_image(self, image: Any, prompt: str) -> Dict[str, Any]:
        return self.heavy_runtime.analyze_image(image, prompt)

    def ground_screenshot(self, image: Any, instruction: str) -> List[Dict[str, Any]]:
        return self.heavy_runtime.ground_screenshot(image, instruction)

    def plan_action_json(self, goal: str, system_prompt: str = "") -> str:
        return self.generate_plan(goal, system_prompt)

    def switch_profile(self, profile_name: str) -> None:
        logger.info(f"[LocalModelEngine] Profile switch requested: {profile_name}")

    def load_models(self) -> None:
        pass

    def load_profile_async(self, profile_name: str) -> None:
        pass

    def unload_models(self) -> None:
        pass


_instance: Optional[LocalModelEngine] = None


def get_local_model_engine() -> LocalModelEngine:
    """Returns the global LocalModelEngine instance."""
    global _instance
    if _instance is None:
        _instance = LocalModelEngine.get_instance()
    return _instance
