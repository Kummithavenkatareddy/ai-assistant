"""
Local Model Engine — two-tier persistent runtime for on-device OpenVINO models.

sam supports two local model tiers:
  1. FAST LOCAL:
     - Model: Qwen3-1.7B-int4-ov
     - Location: ./models/qwen3-1.7b-int4-ov
     - Runtime: OpenVINO GenAI LLMPipeline (Device: AUTO / GPU)
     - Responsibilities: Lightweight text generation, simple chat, fast classification,
       command routing assistance, short summaries.
     - Kept warm and resident after startup.

  2. HEAVY LOCAL:
     - Model: Qwen2.5-VL-7B-int4
     - Location: ./models/Qwen2.5-VL-7B-int4
     - Runtime: OpenVINO GenAI VLMPipeline (Device: GPU) + PyTorch fallback
     - Responsibilities: Vision understanding, screen analysis, UI grounding,
       and complex action planning.
     - Kept resident after startup.
"""

import gc
import json
import os
import re
import time
import uuid
import threading
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional, Union

from PIL import Image

from logs.logger import logger
from core.exceptions import LocalInferenceError

FAST_MODEL_NAME = "Qwen3-1.7B-int4-ov"
DEFAULT_FAST_MODEL_PATH = "./models/qwen3-1.7b-int4-ov"

HEAVY_MODEL_NAME = "Qwen2.5-VL-7B-int4"
DEFAULT_HEAVY_MODEL_PATH = "./models/Qwen2.5-VL-7B-int4"

# Legacy alias for backward compatibility
MODEL_NAME = HEAVY_MODEL_NAME
DEFAULT_MODEL_PATH = DEFAULT_HEAVY_MODEL_PATH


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


# ---------------------------------------------------------------------------
# Config Loader & Imports
# ---------------------------------------------------------------------------

_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "models_config.json",
)


def _load_config() -> Dict[str, Any]:
    """Reads and validates config/models_config.json."""
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        logger.warning(f"[LocalModelEngine] Config file not found at {_CONFIG_PATH}. Using defaults.")
    except json.JSONDecodeError as exc:
        logger.warning(f"[LocalModelEngine] Invalid JSON in config ({exc}). Using defaults.")

    return {
        "fast_local": {
            "model": FAST_MODEL_NAME,
            "path": DEFAULT_FAST_MODEL_PATH,
            "device": "AUTO",
            "max_new_tokens": 512,
        },
        "heavy_local": {
            "model": HEAVY_MODEL_NAME,
            "path": DEFAULT_HEAVY_MODEL_PATH,
            "device": "GPU",
            "max_new_tokens": 1024,
        },
        "active_model": HEAVY_MODEL_NAME,
        "model_path": DEFAULT_HEAVY_MODEL_PATH,
        "device": "GPU",
        "fallback_enabled": True,
    }


def _import_torch():
    """Lazily imports PyTorch."""
    try:
        import torch
        return torch
    except ImportError as exc:
        raise LocalInferenceError(
            "PyTorch is not installed.",
            user_message="Local inference requires PyTorch.",
            root_cause=exc,
        )


def _import_transformers():
    """Lazily imports Hugging Face transformers."""
    try:
        from transformers import AutoModelForImageTextToText, AutoProcessor, AutoTokenizer
        return AutoModelForImageTextToText, AutoProcessor, AutoTokenizer
    except ImportError:
        try:
            from transformers import Qwen2_5_VLForConditionalGeneration, AutoProcessor, AutoTokenizer
            return Qwen2_5_VLForConditionalGeneration, AutoProcessor, AutoTokenizer
        except ImportError:
            try:
                from transformers import AutoModelForVision2Seq, AutoProcessor, AutoTokenizer
                return AutoModelForVision2Seq, AutoProcessor, AutoTokenizer
            except ImportError:
                try:
                    from transformers import AutoModelForCausalLM, AutoProcessor, AutoTokenizer
                    return AutoModelForCausalLM, AutoProcessor, AutoTokenizer
                except ImportError as exc:
                    raise LocalInferenceError(
                        "Transformers library is not installed.",
                        user_message="Local inference requires transformers.",
                        root_cause=exc,
                    )


def _import_openvino_genai():
    """Lazily imports OpenVINO GenAI for fast on-device int4 inference."""
    try:
        import openvino_genai as ov_genai
        import openvino as ov
        return ov_genai, ov
    except ImportError:
        return None, None


# ---------------------------------------------------------------------------
# Tier 1: FastLocalRuntime (Qwen3-1.7B-int4-ov)
# ---------------------------------------------------------------------------

class FastLocalRuntime:
    """
    Dedicated Fast Local Model Runtime for Qwen3-1.7B-int4-ov.
    Loaded once, warmed up, and kept warm throughout session for fast chat and intent tasks.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = (config or {}).get("fast_local", {})
        self._model_name: str = cfg.get("model", FAST_MODEL_NAME)
        self._model_path: str = os.path.abspath(cfg.get("path", DEFAULT_FAST_MODEL_PATH))
        self._target_device: str = cfg.get("device", "AUTO")
        self._max_new_tokens: int = cfg.get("max_new_tokens", 512)

        self._pipeline = None
        self._tokenizer = None
        self._device_used: str = "CPU"
        self._state: LocalModelEngineState = LocalModelEngineState.IDLE
        self._is_loaded: bool = False
        self._is_available: bool = True
        self._load_time_s: float = 0.0
        self._warmup_time_s: float = 0.0

        self._lock = threading.Lock()
        self._inference_lock = threading.Lock()

        logger.info(
            f"[FastLocalRuntime] Initialized config — model='{self._model_name}', "
            f"path='{self._model_path}', target_device='{self._target_device}'"
        )

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def model_path(self) -> str:
        return self._model_path

    @property
    def is_loaded(self) -> bool:
        return self._is_loaded

    @property
    def is_available(self) -> bool:
        return self._is_available

    @property
    def state(self) -> LocalModelEngineState:
        return self._state

    @property
    def device(self) -> str:
        return self._device_used

    def load_and_warmup(self) -> None:
        """Loads the OpenVINO LLMPipeline and runs a lightweight warmup generation."""
        from config.settings import get_llm_mode
        if get_llm_mode() == "CLOUD":
            logger.info("[FastLocalRuntime] SAM_LLM_MODE is CLOUD. Aborting fast local model loading.")
            self._is_available = False
            return

        if self._is_loaded:
            return

        if not self._is_available:
            raise LocalInferenceError(
                f"Fast local model {self._model_name} is marked as unavailable.",
                user_message="Fast local model is unavailable.",
            )

        with self._lock:
            if self._is_loaded:
                return

            self._state = LocalModelEngineState.LOADING
            t0 = time.time()
            logger.info(f"[FastLocalRuntime] Loading OpenVINO LLMPipeline from '{self._model_path}'...")
            logger.info("[MODEL] FAST_LOCAL_LOAD_STARTED")

            ov_genai, ov = _import_openvino_genai()
            if ov_genai is None:
                self._is_available = False
                self._state = LocalModelEngineState.FAILED
                err = "OpenVINO GenAI is not installed or importable."
                logger.error(f"[FastLocalRuntime] {err}")
                logger.error(f"[MODEL] FAST_LOCAL_LOAD_FAILED error=\"{err}\"")
                raise LocalInferenceError(err)

            if not os.path.exists(self._model_path):
                self._is_available = False
                self._state = LocalModelEngineState.FAILED
                err = f"Model directory '{self._model_path}' does not exist."
                logger.error(f"[FastLocalRuntime] {err}")
                logger.error(f"[MODEL] FAST_LOCAL_LOAD_FAILED error=\"{err}\"")
                raise FileNotFoundError(err)

            # Device selection (AUTO preferred; fallback to GPU / CPU)
            target_device = self._target_device
            try:
                if ov is not None:
                    avail_devices = ov.Core().available_devices
                    if target_device.upper() in avail_devices:
                        target_device = target_device.upper()
                    elif target_device.upper() == "AUTO":
                        target_device = "AUTO"
                    elif "GPU" in avail_devices:
                        target_device = "GPU"
                    else:
                        target_device = "CPU"
            except Exception as dev_err:
                logger.warning(f"[FastLocalRuntime] Device query error ({dev_err}). Defaulting to {target_device}.")

            try:
                gc.collect()
                self._pipeline = ov_genai.LLMPipeline(self._model_path, target_device)
                self._tokenizer = self._pipeline.get_tokenizer()
                self._device_used = target_device
                self._load_time_s = time.time() - t0
                logger.info(
                    f"[FastLocalRuntime] Model loaded successfully ({self._load_time_s:.2f}s) "
                    f"on device '{target_device}'"
                )
                logger.info("[MODEL] FAST_LOCAL_LOAD_COMPLETED")
            except Exception as load_exc:
                self._is_available = False
                self._state = LocalModelEngineState.FAILED
                logger.error(f"[FastLocalRuntime] Pipeline loading failed: {load_exc}")
                logger.error(f"[MODEL] FAST_LOCAL_LOAD_FAILED error=\"{load_exc}\"")
                raise LocalInferenceError(
                    f"Failed to load fast local model {self._model_name}: {load_exc}",
                    root_cause=load_exc,
                )

            # Startup Warmup (Prompt: "Respond with OK.")
            try:
                tw0 = time.time()
                warm_out = str(self._pipeline.generate("Respond with OK.", max_new_tokens=10)).strip()
                self._warmup_time_s = time.time() - tw0
                self._is_loaded = True
                self._state = LocalModelEngineState.READY
                logger.info(
                    f"[FastLocalRuntime] Warmup complete in {self._warmup_time_s:.2f}s "
                    f"(sample: '{warm_out[:20]}') -> READY"
                )
                logger.info("[MODEL] FAST_LOCAL_READY")
            except Exception as warm_exc:
                logger.warning(f"[FastLocalRuntime] Warmup execution warning: {warm_exc}")
                self._is_loaded = True
                self._state = LocalModelEngineState.DEGRADED
                logger.info("[MODEL] FAST_LOCAL_READY state=DEGRADED")

    def generate(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
        max_new_tokens: Optional[int] = None,
    ) -> str:
        """
        Executes fast text generation on resident Qwen3-1.7B-int4-ov.
        Thread-safe execution using self._inference_lock.
        """
        from config.settings import get_llm_mode
        if get_llm_mode() == "CLOUD":
            raise LocalInferenceError(
                "Fast local model is disabled in CLOUD LLM mode.",
                user_message="Local models disabled in cloud mode.",
            )

        if not self._is_available:
            raise LocalInferenceError(
                "Fast local runtime is marked as unavailable.",
                user_message="Fast local AI model is unavailable.",
            )

        if not self._is_loaded:
            self.load_and_warmup()

        req_id = uuid.uuid4().hex[:8]
        limit_tokens = max_new_tokens or self._max_new_tokens

        with self._inference_lock:
            start_time = time.time()
            try:
                # Format with chat template if available
                if self._tokenizer is not None:
                    messages = [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ]
                    formatted_prompt = self._tokenizer.apply_chat_template(messages, add_generation_prompt=True)
                else:
                    formatted_prompt = (
                        f"<|im_start|>system\n{system_prompt}<|im_end|>\n"
                        f"<|im_start|>user\n{prompt}<|im_end|>\n"
                        f"<|im_start|>assistant\n"
                    )

                raw_output = str(self._pipeline.generate(formatted_prompt, max_new_tokens=limit_tokens)).strip()
                latency_s = time.time() - start_time
                latency_ms = latency_s * 1000.0

                result = clean_thinking_tags(raw_output)

                logger.info(
                    f"[AI] request_id={req_id} tier=FAST_LOCAL provider=LOCAL "
                    f"model={self._model_name} runtime=OPENVINO device={self._device_used} "
                    f"latency_ms={latency_ms:.1f}"
                )
                return result

            except Exception as exc:
                latency_ms = (time.time() - start_time) * 1000.0
                logger.error(
                    f"[AI] request_id={req_id} tier=FAST_LOCAL provider=LOCAL "
                    f"model={self._model_name} runtime=OPENVINO device={self._device_used} "
                    f"FAILED latency_ms={latency_ms:.1f} error={exc}"
                )
                raise LocalInferenceError(f"Fast local inference failed: {exc}", root_cause=exc)

    def unload(self) -> None:
        """
        Safely unloads Qwen3-1.7B OpenVINO pipeline and releases associated memory.
        Waits for active inference to finish/cancel before releasing.
        """
        with self._inference_lock:
            with self._lock:
                if not self._is_loaded and self._pipeline is None:
                    self._state = LocalModelEngineState.IDLE
                    return
                logger.info(f"[FastLocalRuntime] Unloading {self._model_name}...")
                self._is_loaded = False
                self._state = LocalModelEngineState.IDLE
                self._pipeline = None
                self._tokenizer = None
                gc.collect()
                logger.info(f"[FastLocalRuntime] Unloaded {self._model_name} successfully.")

    def get_memory_mb(self) -> float:
        """Returns approximate resident memory for Qwen3-1.7B."""
        return 1450.0 if self._is_loaded else 0.0

    def get_status(self) -> Dict[str, Any]:
        return {
            "tier": "FAST_LOCAL",
            "model": self._model_name,
            "runtime": "openvino",
            "path": self._model_path,
            "device": self._device_used,
            "loaded": self._is_loaded,
            "memory_mb": self.get_memory_mb(),
            "state": self._state.value if isinstance(self._state, LocalModelEngineState) else str(self._state),
            "available": self._is_available,
            "load_time_s": self._load_time_s,
            "warmup_time_s": self._warmup_time_s,
        }


# ---------------------------------------------------------------------------
# Tier 2: HeavyLocalRuntime (Qwen2.5-VL-7B-int4)
# ---------------------------------------------------------------------------

class HeavyLocalRuntime:
    """
    Heavy Local Model Runtime for Qwen2.5-VL-7B-int4.
    Dedicated to visual UI grounding and complex multi-step action planning.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = (config or {}).get("heavy_local", {})
        self._model_name: str = cfg.get("model", (config or {}).get("active_model", HEAVY_MODEL_NAME))
        self._model_path: str = os.path.abspath(
            cfg.get("path", (config or {}).get("model_path", DEFAULT_HEAVY_MODEL_PATH))
        )
        self._device: str = cfg.get("device", (config or {}).get("device", "GPU"))
        self._fallback_enabled: bool = (config or {}).get("fallback_enabled", True)

        self.vision_pipeline = None
        self.text_pipeline = None
        self._ov_device_used: str = "CPU"
        self._use_openvino: bool = False

        self._pt_model = None
        self._pt_processor = None
        self._pt_tokenizer = None

        self._lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._models_loaded: bool = False
        self._state: LocalModelEngineState = LocalModelEngineState.IDLE
        self._is_available: bool = True
        self._load_time_s: float = 0.0

        logger.info(
            f"[HeavyLocalRuntime] Initialized config — model='{self._model_name}', "
            f"path='{self._model_path}', target_device='{self._device}'"
        )

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def model_path(self) -> str:
        return self._model_path

    @property
    def is_loaded(self) -> bool:
        return self._models_loaded

    @property
    def is_available(self) -> bool:
        return self._is_available

    @property
    def state(self) -> LocalModelEngineState:
        return self._state

    @property
    def device(self) -> str:
        return self._ov_device_used if self._use_openvino else self._device

    def load_models(self) -> None:
        """Loads Qwen2.5-VL-7B-int4. Safe to call multiple times."""
        from config.settings import get_llm_mode
        if get_llm_mode() == "CLOUD":
            logger.info("[HeavyLocalRuntime] SAM_LLM_MODE is CLOUD. Aborting heavy local model loading.")
            self._is_available = False
            return

        if self._models_loaded:
            return

        if not self._is_available:
            raise LocalInferenceError(
                f"Heavy local model {self._model_name} is marked unavailable.",
                user_message="Heavy local AI model is unavailable.",
            )

        with self._lock:
            if self._models_loaded:
                return

            self._state = LocalModelEngineState.LOADING
            t0 = time.time()
            logger.info(f"[HeavyLocalRuntime] Initializing {self._model_name}")
            logger.info("[MODEL] HEAVY_LOCAL_LOADING startup_blocking=false")
            logger.info(f"[HeavyLocalRuntime] Loading OpenVINO pipeline from '{self._model_path}'...")

            ov_genai, ov = _import_openvino_genai()
            ov_exc_reason = None

            # 1. Primary: OpenVINO GenAI VLMPipeline
            if ov_genai is not None:
                try:
                    gc.collect()
                    target_ov_device = "CPU"
                    ov_cache_dir = os.path.abspath("./cache/openvino")
                    os.makedirs(ov_cache_dir, exist_ok=True)

                    if ov is not None:
                        try:
                            core_devices = ov.Core().available_devices
                            if self._device.upper() in core_devices:
                                target_ov_device = self._device.upper()
                            elif "GPU" in core_devices:
                                target_ov_device = "GPU"
                            elif "NPU" in core_devices:
                                target_ov_device = "NPU"
                            ov.Core().set_property({"CACHE_DIR": ov_cache_dir})
                        except Exception as dev_err:
                            logger.warning(f"[HeavyLocalRuntime] Could not inspect devices: {dev_err}")

                    logger.info(f"[HeavyLocalRuntime] Selected OpenVINO device: '{target_ov_device}'")

                    if os.path.exists(self._model_path):
                        ov_bin_path = os.path.join(self._model_path, "openvino_language_model.bin")
                        if not os.path.exists(ov_bin_path):
                            err_msg = (
                                f"OpenVINO language model weights missing: '{ov_bin_path}' does not exist."
                            )
                            logger.error(f"[HeavyLocalRuntime] {err_msg}")
                            raise FileNotFoundError(err_msg)

                        self.vision_pipeline = ov_genai.VLMPipeline(self._model_path, target_ov_device)
                        self.text_pipeline = self.vision_pipeline
                        self._ov_device_used = target_ov_device
                        self._use_openvino = True
                        self._models_loaded = True
                        self._state = LocalModelEngineState.READY
                        self._load_time_s = time.time() - t0
                        logger.info(f"[HeavyLocalRuntime] Model loaded successfully ({self._load_time_s:.2f}s)")
                        logger.info("[MODEL] HEAVY_LOCAL_READY")
                        return
                    else:
                        logger.warning(f"[HeavyLocalRuntime] Model directory '{self._model_path}' not found.")
                except Exception as ov_exc:
                    ov_exc_reason = str(ov_exc)
                    logger.warning(f"[HeavyLocalRuntime] OpenVINO loading failed for '{self._model_name}': {ov_exc}")

            # Check PyTorch fallback files
            has_pt_files = any(
                os.path.exists(os.path.join(self._model_path, f))
                for f in ("model.safetensors", "pytorch_model.bin", "model.safetensors.index.json")
            )
            if not has_pt_files:
                self._is_available = False
                self._state = LocalModelEngineState.FAILED
                err_msg = (
                    f"OpenVINO loading failed ({ov_exc_reason or 'missing files'}) and model directory "
                    f"'{self._model_path}' does not contain PyTorch safetensors files."
                )
                logger.error(f"[HeavyLocalRuntime] {err_msg}")
                raise LocalInferenceError(err_msg, user_message="Heavy local model files missing.")

            # 2. PyTorch Fallback
            try:
                torch = _import_torch()
                AutoModelClass, AutoProcessor, AutoTokenizer = _import_transformers()
                target_device = (
                    "cuda"
                    if torch.cuda.is_available() and self._device.lower() in ("gpu", "cuda", "auto")
                    else "cpu"
                )
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                gc.collect()

                logger.info(f"[HeavyLocalRuntime] Loading PyTorch model from '{self._model_path}' on '{target_device}'...")
                self._pt_processor = AutoProcessor.from_pretrained(self._model_path, trust_remote_code=True)
                self._pt_tokenizer = getattr(self._pt_processor, "tokenizer", None) or AutoTokenizer.from_pretrained(
                    self._model_path, trust_remote_code=True
                )
                self._pt_model = AutoModelClass.from_pretrained(
                    self._model_path,
                    torch_dtype=torch.float16 if target_device == "cuda" else torch.float32,
                    device_map=target_device if target_device == "cuda" else None,
                    trust_remote_code=True,
                )
                if target_device != "cuda":
                    self._pt_model = self._pt_model.to(target_device)
                self._pt_model.eval()

                self._models_loaded = True
                self._state = LocalModelEngineState.READY
                self._load_time_s = time.time() - t0
                logger.info(f"[HeavyLocalRuntime] PyTorch fallback model loaded successfully ({self._load_time_s:.2f}s)")
                return

            except Exception as exc:
                self._is_available = False
                self._state = LocalModelEngineState.FAILED
                logger.error(f"[HeavyLocalRuntime] Model initialization failed: {exc}")
                raise LocalInferenceError(
                    f"Failed to load heavy model {self._model_name}: {exc}",
                    user_message="Heavy local model initialization failed.",
                    root_cause=exc,
                )

    def generate_plan(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
    ) -> str:
        """Complex reasoning and action planning via Qwen2.5-VL-7B-int4."""
        from config.settings import get_llm_mode
        if get_llm_mode() == "CLOUD":
            raise LocalInferenceError(
                "Heavy local model is disabled in CLOUD LLM mode.",
                user_message="Local models disabled in cloud mode.",
            )

        if not self._is_available:
            raise LocalInferenceError("Heavy local model engine is marked as unavailable.")

        self.load_models()

        req_id = uuid.uuid4().hex[:8]
        with self._inference_lock:
            start_time = time.time()
            if self._use_openvino:
                try:
                    if not self.vision_pipeline:
                        raise LocalInferenceError("OpenVINO VLMPipeline is not loaded.")

                    full_prompt = f"{system_prompt}\n\n{prompt}"
                    raw_res = str(self.vision_pipeline.generate(full_prompt, max_new_tokens=1024)).strip()
                    latency_s = time.time() - start_time
                    latency_ms = latency_s * 1000.0

                    logger.info(
                        f"[AI] request_id={req_id} tier=HEAVY_LOCAL provider=LOCAL "
                        f"model={self._model_name} runtime=OPENVINO device={self._ov_device_used} "
                        f"latency_ms={latency_ms:.1f}"
                    )
                    return raw_res
                except Exception as exc:
                    latency_ms = (time.time() - start_time) * 1000.0
                    logger.error(
                        f"[AI] request_id={req_id} tier=HEAVY_LOCAL provider=LOCAL "
                        f"model={self._model_name} runtime=OPENVINO device={self._ov_device_used} "
                        f"FAILED latency_ms={latency_ms:.1f} error={exc}"
                    )
                    raise LocalInferenceError(f"OpenVINO text generation failed: {exc}", root_cause=exc)

            # PyTorch fallback
            torch = _import_torch()
            try:
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ]
                text_input = self._pt_tokenizer.apply_chat_template(
                    messages, tokenize=False, add_generation_prompt=True
                )
                inputs = self._pt_tokenizer(text_input, return_tensors="pt").to(self._pt_model.device)

                with torch.no_grad():
                    output_ids = self._pt_model.generate(
                        **inputs,
                        max_new_tokens=1024,
                        do_sample=False,
                    )

                input_len = inputs["input_ids"].shape[-1]
                generated_ids = output_ids[0][input_len:]
                result = self._pt_tokenizer.decode(generated_ids, skip_special_tokens=True).strip()
                latency_s = time.time() - start_time
                latency_ms = latency_s * 1000.0

                logger.info(
                    f"[AI] request_id={req_id} tier=HEAVY_LOCAL provider=LOCAL "
                    f"model={self._model_name} runtime=PYTORCH device={self._device} "
                    f"latency_ms={latency_ms:.1f}"
                )
                return result

            except Exception as exc:
                raise LocalInferenceError(
                    f"generate_plan PyTorch failed: {exc}",
                    user_message="Local text generation failed.",
                    root_cause=exc,
                )

    def analyze_image(
        self,
        image_path_or_pil: Union[str, Path, Image.Image],
        prompt: str = "Identify all UI elements on this screen. Return JSON with keys: application, screen_type, summary, visible_elements (array of {type, label, confidence, bounding_box, text}), important_text, errors, ocr_text.",
    ) -> Dict[str, Any]:
        """Visual UI grounding using resident Qwen2.5-VL-7B-int4."""
        from config.settings import get_llm_mode
        if get_llm_mode() == "CLOUD":
            raise LocalInferenceError(
                "Heavy local model is disabled in CLOUD LLM mode.",
                user_message="Local models disabled in cloud mode.",
            )

        if not self._is_available:
            raise LocalInferenceError("Heavy local model engine is marked as unavailable.")

        self.load_models()

        if isinstance(image_path_or_pil, (str, Path)):
            image_path = Path(image_path_or_pil)
            if not image_path.exists():
                raise LocalInferenceError(f"Image file not found: {image_path}")
            pil_image = Image.open(image_path).convert("RGB")
        elif isinstance(image_path_or_pil, Image.Image):
            pil_image = image_path_or_pil.convert("RGB")
        else:
            raise LocalInferenceError(f"Unsupported image input type: {type(image_path_or_pil)}")

        req_id = uuid.uuid4().hex[:8]
        with self._inference_lock:
            start_time = time.time()
            if self._use_openvino:
                try:
                    if not self.vision_pipeline:
                        raise LocalInferenceError("OpenVINO VLMPipeline is not loaded.")
                    import openvino as ov
                    import numpy as np

                    img_np = np.array(pil_image)
                    ov_tensor = ov.Tensor(img_np)
                    system_prompt = (
                        "You are a UI visual parser. Locate UI elements on screen and respond ONLY "
                        "with a raw JSON array: [{\"label\": \"...\", \"box_2d\": [ymin, xmin, ymax, xmax], \"type\": \"...\"}]. "
                        "Do not output markdown blocks or conversational text."
                    )
                    full_prompt = f"{system_prompt}\n\n{prompt}"

                    raw_output = str(
                        self.vision_pipeline.generate(full_prompt, image=ov_tensor, max_new_tokens=512)
                    ).strip()
                    latency_s = time.time() - start_time
                    latency_ms = latency_s * 1000.0

                    logger.info(
                        f"[AI] request_id={req_id} tier=HEAVY_LOCAL provider=LOCAL "
                        f"model={self._model_name} runtime=OPENVINO device={self._ov_device_used} "
                        f"latency_ms={latency_ms:.1f}"
                    )
                    return self._parse_vision_output(raw_output)
                except Exception as exc:
                    latency_ms = (time.time() - start_time) * 1000.0
                    logger.error(
                        f"[AI] request_id={req_id} tier=HEAVY_LOCAL provider=LOCAL "
                        f"model={self._model_name} runtime=OPENVINO device={self._ov_device_used} "
                        f"FAILED latency_ms={latency_ms:.1f} error={exc}"
                    )
                    raise LocalInferenceError(f"OpenVINO vision analysis failed: {exc}", root_cause=exc)

            # PyTorch fallback
            torch = _import_torch()
            try:
                messages = [
                    {"role": "system", "content": "You are a UI visual parser. Respond with JSON array of UI elements."},
                    {
                        "role": "user",
                        "content": [
                            {"type": "image", "image": pil_image},
                            {"type": "text", "text": prompt},
                        ],
                    },
                ]
                text_prompt = self._pt_processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
                inputs = self._pt_processor(
                    text=[text_prompt],
                    images=[pil_image],
                    return_tensors="pt",
                    padding=True,
                ).to(self._pt_model.device)

                with torch.no_grad():
                    output_ids = self._pt_model.generate(
                        **inputs,
                        max_new_tokens=512,
                        do_sample=False,
                    )

                input_len = inputs["input_ids"].shape[-1]
                generated_ids = output_ids[0][input_len:]
                raw_output = self._pt_processor.decode(generated_ids, skip_special_tokens=True).strip()
                latency_s = time.time() - start_time
                latency_ms = latency_s * 1000.0

                logger.info(
                    f"[AI] request_id={req_id} tier=HEAVY_LOCAL provider=LOCAL "
                    f"model={self._model_name} runtime=PYTORCH device={self._device} "
                    f"latency_ms={latency_ms:.1f}"
                )
                return self._parse_vision_output(raw_output)

            except Exception as exc:
                raise LocalInferenceError(f"analyze_image PyTorch failed: {exc}", root_cause=exc)

    @staticmethod
    def _parse_vision_output(raw: str) -> Dict[str, Any]:
        """Multi-stage JSON extraction for VL model output."""
        output_text = str(raw or "").strip()
        if not output_text:
            logger.warning("[HeavyLocalRuntime] Vision output text is empty.")
            return {"elements": [], "raw_output": "", "parse_error": True}

        parsed = extract_json_from_vl(output_text)
        if parsed is None:
            logger.warning("[HeavyLocalRuntime] Could not parse JSON from vision output — returning raw.")
            return {"raw_output": output_text, "elements": [], "parse_error": True}

        if isinstance(parsed, dict):
            return parsed
        elif isinstance(parsed, list):
            return {"elements": parsed, "raw_output": output_text}

        return {"raw_output": output_text, "elements": [], "parse_error": True}

    def unload(self) -> None:
        """
        Safely unloads Qwen2.5-VL-7B runtime and releases associated memory/resources.
        Waits for active inference to finish/cancel before releasing.
        """
        with self._inference_lock:
            with self._lock:
                if not self._models_loaded and self.vision_pipeline is None and self._pt_model is None:
                    self._state = LocalModelEngineState.IDLE
                    return
                logger.info(f"[HeavyLocalRuntime] Unloading {self._model_name}...")
                self._models_loaded = False
                self._state = LocalModelEngineState.IDLE
                self.vision_pipeline = None
                self.text_pipeline = None
                self._pt_model = None
                self._pt_processor = None
                self._pt_tokenizer = None
                gc.collect()
                try:
                    torch = _import_torch()
                    if torch is not None and torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except Exception:
                    pass
                logger.info(f"[HeavyLocalRuntime] Unloaded {self._model_name} successfully.")

    def get_memory_mb(self) -> float:
        """Returns approximate resident memory for Qwen2.5-VL-7B."""
        return 4900.0 if self._models_loaded else 0.0

    def get_status(self) -> Dict[str, Any]:
        return {
            "tier": "HEAVY_LOCAL",
            "model": self._model_name,
            "runtime": "openvino" if self._use_openvino else "pytorch",
            "path": self._model_path,
            "device": self.device,
            "loaded": self._models_loaded,
            "memory_mb": self.get_memory_mb(),
            "state": self._state.value if isinstance(self._state, LocalModelEngineState) else str(self._state),
            "available": self._is_available,
            "load_time_s": self._load_time_s,
        }


# ---------------------------------------------------------------------------
# Unified LocalModelEngine Gateway (Singleton)
# ---------------------------------------------------------------------------

class LocalModelEngine:
    """
    Unified Local Model Gateway managing both Fast (Qwen3-1.7B) and
    Heavy (Qwen2.5-VL-7B) on-device OpenVINO runtime instances.
    Maintains 100% backward compatibility with legacy LocalModelEngine interface.
    """

    def __init__(self):
        self._config: Dict[str, Any] = _load_config()
        self.fast_runtime = FastLocalRuntime(self._config)
        self.heavy_runtime = HeavyLocalRuntime(self._config)
        self._fallback_enabled: bool = self._config.get("fallback_enabled", True)
        self._lock = threading.Lock()

        logger.info(
            f"[LocalModelEngine] Initialized gateway — "
            f"Fast: {self.fast_runtime.model_name}, Heavy: {self.heavy_runtime.model_name}"
        )

    # ── Backward Compatible Properties ───────────────────────────────────

    @property
    def state(self) -> LocalModelEngineState:
        return self.heavy_runtime.state

    @property
    def profile_name(self) -> str:
        return self.heavy_runtime.model_name

    @property
    def profile_type(self) -> str:
        return "unified"

    @property
    def device(self) -> str:
        return self.heavy_runtime.device

    @property
    def is_loaded(self) -> bool:
        return self.heavy_runtime.is_loaded

    @property
    def vision_pipeline(self):
        return self.heavy_runtime.vision_pipeline

    @vision_pipeline.setter
    def vision_pipeline(self, value):
        self.heavy_runtime.vision_pipeline = value

    @property
    def text_pipeline(self):
        return self.heavy_runtime.text_pipeline

    @text_pipeline.setter
    def text_pipeline(self, value):
        self.heavy_runtime.text_pipeline = value

    @property
    def _is_local_available(self) -> bool:
        return self.heavy_runtime.is_available or self.fast_runtime.is_available

    @_is_local_available.setter
    def _is_local_available(self, value: bool):
        self.heavy_runtime._is_available = value

    # ── Lifecycle & Loading ──────────────────────────────────────────────

    def initialize(self) -> None:
        """Entry point to initialize both local models."""
        self.load_models()

    def load_models(self) -> None:
        """Loads heavy model (and fast model if configured). Safe to call multiple times."""
        from config.settings import get_llm_mode
        if get_llm_mode() == "CLOUD":
            logger.info("[LocalModelEngine] SAM_LLM_MODE is CLOUD. Skipping load_models.")
            self.fast_runtime._is_available = False
            self.heavy_runtime._is_available = False
            return

        # Load heavy model
        try:
            self.heavy_runtime.load_models()
        except Exception as e:
            logger.warning(f"[LocalModelEngine] Heavy model load warning: {e}")

        # Load fast model
        try:
            self.fast_runtime.load_and_warmup()
        except Exception as e:
            logger.warning(f"[LocalModelEngine] Fast model load warning: {e}")

    def load_profile_async(self, profile_name: str) -> None:
        """
        Asynchronously loads and warms up both models in separate background threads
        so sam startup remains completely responsive.
        Fast Qwen3 loads first and becomes usable immediately!
        """
        from config.settings import get_llm_mode
        if profile_name in ("CLOUD", "CLOUD_ONLY") or get_llm_mode() == "CLOUD":
            self.fast_runtime._is_available = False
            self.heavy_runtime._is_available = False
            logger.info("[LocalModelEngine] CLOUD LLM mode active — local models will NOT be loaded.")
            return

        def _fast_loader():
            logger.info("[THREAD] START name=FastLocalModelLoaderThread daemon=True")
            logger.info("[MODEL] FAST_LOCAL_LOAD_CALLBACK_ENTERED")
            try:
                self.fast_runtime.load_and_warmup()
                from core.event_bus import get_event_bus
                get_event_bus().publish("fast_local_model_ready", {"model": self.fast_runtime.model_name, "state": "READY"})
            except Exception as exc:
                logger.warning(f"[LocalModelEngine] Background fast model load failed: {exc}")
                logger.info(f"[MODEL] FAST_LOCAL_FAILED error=\"{exc}\"")
            finally:
                logger.info("[MODEL] FAST_LOCAL_LOAD_CALLBACK_EXITED")
                logger.info("[THREAD] STOP name=FastLocalModelLoaderThread")

        def _heavy_loader():
            logger.info("[THREAD] START name=HeavyLocalModelLoaderThread daemon=True")
            try:
                self.heavy_runtime.load_models()
                from core.event_bus import get_event_bus
                get_event_bus().publish("local_model_ready", {"profile": self.heavy_runtime.model_name, "state": "READY"})
            except Exception as exc:
                logger.warning(f"[LocalModelEngine] Background heavy model load failed: {exc}")
                logger.info(f"[MODEL] HEAVY_LOCAL_FAILED startup_blocking=false error=\"{exc}\"")
            finally:
                logger.info("[THREAD] STOP name=HeavyLocalModelLoaderThread")

        # Launch background loaders
        threading.Thread(target=_fast_loader, name="FastLocalModelLoaderThread", daemon=True).start()
        threading.Thread(target=_heavy_loader, name="HeavyLocalModelLoaderThread", daemon=True).start()

    def unload_models(self) -> None:
        """
        Stops new local inference, safely unloads Qwen3-1.7B and Qwen2.5-VL-7B models,
        releases OpenVINO compiled models/pipelines, releases memory, runs safe GC,
        and confirms resource release.
        """
        with self._lock:
            logger.info("[LocalModelEngine] Releasing on-device local model resources...")
            # 1. Stop new local inference
            self.fast_runtime._is_available = False
            self.heavy_runtime._is_available = False

            # 2. Wait for active inference to finish/cancel & unload runtimes
            self.fast_runtime.unload()
            self.heavy_runtime.unload()

            # 3. Release memory and run GC
            gc.collect()

            # 4. Confirmation
            is_unloaded = (not self.fast_runtime.is_loaded) and (not self.heavy_runtime.is_loaded)
            status_str = "UNLOADED" if is_unloaded else "LOADED"
            logger.info(f"[LocalModelEngine] LOCAL_MODELS: {status_str}")
            logger.info(f"[LocalModelEngine] FAST_MODEL_MEMORY: {self.fast_runtime.get_memory_mb():.1f} MB ({status_str.lower()})")
            logger.info(f"[LocalModelEngine] HEAVY_MODEL_MEMORY: {self.heavy_runtime.get_memory_mb():.1f} MB ({status_str.lower()})")

            try:
                from core.event_bus import get_event_bus
                get_event_bus().publish("local_models_unloaded", {"state": status_str})
            except Exception:
                pass

    def switch_llm_mode(self, new_mode: str) -> None:
        """
        Transitions runtime dynamically between LOCAL and CLOUD LLM modes:
        LOCAL -> CLOUD:
          1. Stop new local inference.
          2. Wait for active local inference to finish/cancel safely.
          3. Unload Qwen3 runtime.
          4. Unload Qwen2.5-VL runtime.
          5. Release OpenVINO compiled models/pipelines.
          6. Release associated model memory/resources.
          7. Run safe garbage collection where appropriate.
          8. Confirm local model resources are released.
          9. Start cloud provider mode.
        CLOUD -> LOCAL:
          Initialize local models only when LOCAL mode is selected.
        """
        target = str(new_mode).strip().upper()
        if target == "CLOUD":
            logger.info("[LocalModelEngine] Executing dynamic transition: LOCAL -> CLOUD")
            self.unload_models()
            os.environ["SAM_LLM_MODE"] = "CLOUD"
            os.environ["SAM_LLM_ENGINE"] = "CLOUD"
            logger.info("[LocalModelEngine] Dynamic transition to CLOUD complete. Cloud provider mode active.")
        elif target == "LOCAL":
            logger.info("[LocalModelEngine] Executing dynamic transition: CLOUD -> LOCAL")
            os.environ["SAM_LLM_MODE"] = "LOCAL"
            os.environ["SAM_LLM_ENGINE"] = "LOCAL"
            self.fast_runtime._is_available = True
            self.heavy_runtime._is_available = True
            self.load_profile_async(self.profile_name)
            logger.info("[LocalModelEngine] Dynamic transition to LOCAL complete. Background model loaders triggered.")
        else:
            raise ValueError(f"Invalid LLM mode: '{new_mode}'. Expected 'LOCAL' or 'CLOUD'.")

    def switch_profile(self, profile_name: str) -> None:
        """Legacy compatibility wrapper."""
        if profile_name in ("CLOUD", "CLOUD_ONLY"):
            self.unload_models()
            logger.info("[LocalModelEngine] CLOUD_ONLY selected.")
            return
        self.load_models()

    # ── Inference APIs ──────────────────────────────────────────────────

    def generate_fast(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
        max_new_tokens: Optional[int] = None,
    ) -> str:
        """Routes to Tier 1 Fast Local Model (Qwen3-1.7B-int4-ov)."""
        return self.fast_runtime.generate(prompt, system_prompt=system_prompt, max_new_tokens=max_new_tokens)

    def generate_plan(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
    ) -> str:
        """Routes to Tier 2 Heavy Local Model (Qwen2.5-VL-7B-int4) for text reasoning/action planning."""
        return self.heavy_runtime.generate_plan(prompt, system_prompt=system_prompt)

    def analyze_image(
        self,
        image_path_or_pil: Union[str, Path, Image.Image],
        prompt: str = "Identify all UI elements on this screen. Return JSON with keys: application, screen_type, summary, visible_elements (array of {type, label, confidence, bounding_box, text}), important_text, errors, ocr_text.",
    ) -> Dict[str, Any]:
        """Routes to Tier 2 Heavy Local Model (Qwen2.5-VL-7B-int4) for visual UI grounding."""
        return self.heavy_runtime.analyze_image(image_path_or_pil, prompt=prompt)

    # ── Diagnostics & Status ────────────────────────────────────────────

    def get_fast_status(self) -> Dict[str, Any]:
        return self.fast_runtime.get_status()

    def get_heavy_status(self) -> Dict[str, Any]:
        return self.heavy_runtime.get_status()

    def get_status(self) -> Dict[str, Any]:
        """Returns diagnostic dict for health checks / UI display."""
        fast_loaded = self.fast_runtime.is_loaded
        heavy_loaded = self.heavy_runtime.is_loaded
        models_loaded = fast_loaded or heavy_loaded

        fast_mem_mb = self.fast_runtime.get_memory_mb()
        heavy_mem_mb = self.heavy_runtime.get_memory_mb()

        status: Dict[str, Any] = {
            "LOCAL_MODELS": "LOADED" if models_loaded else "UNLOADED",
            "FAST_MODEL_MEMORY": f"{fast_mem_mb:.1f} MB" if fast_loaded else "0.0 MB (unloaded)",
            "HEAVY_MODEL_MEMORY": f"{heavy_mem_mb:.1f} MB" if heavy_loaded else "0.0 MB (unloaded)",
            "fast_local": self.get_fast_status(),
            "heavy_local": self.get_heavy_status(),
            "profile": self.heavy_runtime.model_name,
            "type": "unified",
            "device": self.heavy_runtime.device,
            "loaded": models_loaded,
            "state": self.heavy_runtime.state.value if isinstance(self.heavy_runtime.state, LocalModelEngineState) else str(self.heavy_runtime.state),
            "fallback_enabled": self._fallback_enabled,
        }
        try:
            torch = _import_torch()
            if torch is not None and torch.cuda.is_available():
                status["gpu_name"] = torch.cuda.get_device_name(0)
        except Exception:
            status["gpu_info"] = "unavailable"
        return status


# ---------------------------------------------------------------------------
# Global Singleton Access
# ---------------------------------------------------------------------------

_instance: Optional[LocalModelEngine] = None
_instance_lock = threading.Lock()


def get_local_model_engine() -> LocalModelEngine:
    """Returns the global LocalModelEngine singleton (lazy-initialized)."""
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = LocalModelEngine()
    return _instance
