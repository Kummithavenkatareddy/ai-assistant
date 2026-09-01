"""
Local Model Engine — persistent singleton runtime for Qwen2.5-VL-7B-int4 inference.

Buddy uses exactly ONE local model during normal operation:
    Qwen2.5-VL-7B-int4
    Location: ./models/Qwen2.5-VL-7B-int4
    Runtime: OpenVINO GenAI (Device: GPU)

This single model is loaded ONCE during initialization and kept resident
for the entire assistant session to handle both:
    1. Text reasoning / action planning (generate_plan)
    2. Vision understanding / visual grounding (analyze_image)
"""

import gc
import json
import os
import re
import time
import threading
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional, Union

from PIL import Image

from logs.logger import logger
from core.exceptions import LocalInferenceError

MODEL_NAME = "Qwen2.5-VL-7B-int4"
DEFAULT_MODEL_PATH = "./models/Qwen2.5-VL-7B-int4"

class LocalModelEngineState(str, Enum):
    IDLE = "IDLE"
    LOADING = "LOADING"
    READY = "READY"
    FAILED = "FAILED"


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
    text = text.strip()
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

# ---------------------------------------------------------------------------
# Constants & Config Loader
# ---------------------------------------------------------------------------

_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "models_config.json",
)


def _load_config() -> Dict[str, Any]:
    """Reads and validates *config/models_config.json*."""
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
            return cfg
    except FileNotFoundError:
        logger.warning(f"[LocalModelEngine] Config file not found at {_CONFIG_PATH}. Using defaults.")
    except json.JSONDecodeError as exc:
        logger.warning(f"[LocalModelEngine] Invalid JSON in config ({exc}). Using defaults.")

    return {
        "active_model": MODEL_NAME,
        "model_path": DEFAULT_MODEL_PATH,
        "device": "GPU",
        "fallback_enabled": True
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
# LocalModelEngine Singleton
# ---------------------------------------------------------------------------

class LocalModelEngine:
    """
    Persistent Local Model Engine for Qwen2.5-VL-7B-int4.
    Thread-safe and resident in GPU memory throughout the assistant session.
    """

    def __init__(self):
        self._config: Dict[str, Any] = _load_config()
        self._model_name: str = MODEL_NAME
        self._model_path: str = os.path.abspath(self._config.get("model_path", DEFAULT_MODEL_PATH))
        self._device: str = self._config.get("device", "GPU")
        self._fallback_enabled: bool = self._config.get("fallback_enabled", True)

        # Resident OpenVINO pipeline
        self.vision_pipeline = None
        self.text_pipeline = None
        self._ov_device_used = "CPU"
        self._use_openvino = False

        # Resident PyTorch fallback references
        self._pt_model = None
        self._pt_processor = None
        self._pt_tokenizer = None

        # Thread safety & state management
        self._lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._models_loaded = False
        self._state: LocalModelEngineState = LocalModelEngineState.IDLE
        self._is_local_available = True

        logger.info(
            f"[LocalModelEngine] Initialized instance — model='{self._model_name}', "
            f"path='{self._model_path}', target_device='{self._device}'"
        )

    # ── Property Helpers ────────────────────────────────────────────────

    @property
    def state(self) -> LocalModelEngineState:
        return self._state

    @property
    def profile_name(self) -> str:
        return self._model_name

    @property
    def profile_type(self) -> str:
        return "unified"

    @property
    def device(self) -> str:
        return self._ov_device_used if self._use_openvino else self._device

    @property
    def is_loaded(self) -> bool:
        return self._models_loaded

    # ── Model Initialization & Lifecycle ─────────────────────────────

    def initialize(self) -> None:
        """Explicit entry point to trigger one-time model initialization on startup."""
        self.load_models()

    def load_models(self) -> None:
        """
        Loads the Qwen2.5-VL-7B-int4 model. Safe to call multiple times —
        subsequent calls are no-ops.
        """
        if self._models_loaded:
            return

        if not self._is_local_available:
            raise LocalInferenceError(
                "Local model engine is marked as unavailable.",
                user_message="Local AI model is unavailable.",
            )

        with self._lock:
            if self._models_loaded:
                return

            self._state = LocalModelEngineState.LOADING
            start_load_time = time.time()
            logger.info(f"[LocalModel] Initializing {self._model_name}")
            logger.info(f"[LocalModel] Loading OpenVINO pipeline from '{self._model_path}'...")

            ov_genai, ov = _import_openvino_genai()

            # 1. Primary: Try OpenVINO GenAI loader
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
                            logger.warning(f"[LocalModelEngine] Could not set OpenVINO cache/inspect devices: {dev_err}")

                    logger.info(f"[LocalModelEngine] Selected OpenVINO device: '{target_ov_device}'")

                    if os.path.exists(self._model_path):
                        self.vision_pipeline = ov_genai.VLMPipeline(self._model_path, target_ov_device)
                        self.text_pipeline = self.vision_pipeline
                        self._ov_device_used = target_ov_device
                        self._use_openvino = True
                        self._models_loaded = True
                        self._state = LocalModelEngineState.READY
                        load_duration = time.time() - start_load_time
                        logger.info(f"[LocalModel] Model loaded successfully ({load_duration:.2f}s)")
                        logger.info("[LocalModel] Ready")
                        return
                    else:
                        logger.warning(f"[LocalModelEngine] Model directory '{self._model_path}' not found.")
                except Exception as ov_exc:
                    logger.warning(
                        f"[LocalModelEngine] OpenVINO loading failed for '{self._model_name}': {ov_exc}. "
                        f"Attempting PyTorch fallback..."
                    )

            # 2. Secondary Fallback: PyTorch / Transformers loader
            try:
                torch = _import_torch()
                AutoModelClass, AutoProcessor, AutoTokenizer = _import_transformers()
                target_device = "cuda" if torch.cuda.is_available() and self._device.lower() in ("gpu", "cuda", "auto") else "cpu"

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                gc.collect()

                logger.info(f"[LocalModelEngine] Loading PyTorch model from '{self._model_path}' on '{target_device}'...")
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
                load_duration = time.time() - start_load_time
                logger.info(f"[LocalModel] PyTorch fallback model loaded successfully ({load_duration:.2f}s)")
                logger.info("[LocalModel] Ready")
                return

            except Exception as exc:
                self._is_local_available = False
                self._state = LocalModelEngineState.FAILED
                logger.error(f"[LocalModel] Local model initialization failed: {exc}")
                raise LocalInferenceError(
                    f"Failed to load local model {self._model_name}: {exc}",
                    user_message="Local model initialization failed.",
                    root_cause=exc,
                )

    def _unload_models(self) -> None:
        """Releases all model references so GC can reclaim memory."""
        self.vision_pipeline = None
        self.text_pipeline = None
        self._pt_model = None
        self._pt_processor = None
        self._pt_tokenizer = None
        self._models_loaded = False
        gc.collect()

    # ── Public Inference APIs ───────────────────────────────────────────

    def generate_plan(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
    ) -> str:
        """
        Text reasoning / action planning using resident Qwen2.5-VL-7B-int4.
        Thread-safe execution using self._inference_lock.
        """
        if not self._is_local_available:
            raise LocalInferenceError(
                "Local model engine is marked as unavailable.",
                user_message="Local models are unavailable.",
            )

        self.load_models()

        with self._inference_lock:
            start_time = time.time()
            logger.info(f"[AI] Provider=LOCAL | Model={self._model_name} (Task: Text Inference)")

            if self._use_openvino:
                try:
                    if not self.vision_pipeline:
                        raise LocalInferenceError("OpenVINO VLMPipeline is not loaded.")
                    
                    full_prompt = f"{system_prompt}\n\n{prompt}"
                    raw_res = str(self.vision_pipeline.generate(full_prompt, max_new_tokens=1024)).strip()
                    latency = time.time() - start_time
                    logger.info(f"[LocalModelEngine] generate_plan succeeded | Latency: {latency:.4f}s")
                    return raw_res
                except Exception as exc:
                    logger.error(f"[LocalModelEngine] OpenVINO generate_plan failed: {exc}")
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
                latency = time.time() - start_time
                logger.info(f"[LocalModelEngine] generate_plan PyTorch succeeded | Latency: {latency:.4f}s")
                return result

            except Exception as exc:
                raise LocalInferenceError(
                    f"generate_plan failed: {exc}",
                    user_message="Local text generation failed.",
                    root_cause=exc,
                )

    def analyze_image(
        self,
        image_path_or_pil: Union[str, Path, Image.Image],
        prompt: str = "Identify all UI elements on this screen. Return JSON with keys: application, screen_type, summary, visible_elements (array of {type, label, confidence, bounding_box, text}), important_text, errors, ocr_text.",
    ) -> Dict[str, Any]:
        """
        Visual UI grounding using the SAME resident Qwen2.5-VL-7B-int4 model.
        Thread-safe execution using self._inference_lock.
        """
        if not self._is_local_available:
            raise LocalInferenceError(
                "Local model engine is marked as unavailable.",
                user_message="Local models are unavailable.",
            )

        self.load_models()

        # Normalise input to PIL Image
        if isinstance(image_path_or_pil, (str, Path)):
            image_path = Path(image_path_or_pil)
            if not image_path.exists():
                raise LocalInferenceError(
                    f"Image file not found: {image_path}",
                    user_message="The specified image file does not exist.",
                )
            pil_image = Image.open(image_path).convert("RGB")
        elif isinstance(image_path_or_pil, Image.Image):
            pil_image = image_path_or_pil.convert("RGB")
        else:
            raise LocalInferenceError(
                f"Unsupported image input type: {type(image_path_or_pil)}",
                user_message="Invalid image input for vision analysis.",
            )

        with self._inference_lock:
            start_time = time.time()
            logger.info(f"[AI] Provider=LOCAL | Model={self._model_name} (Task: Vision Inference)")

            if self._use_openvino:
                try:
                    if not self.vision_pipeline:
                        raise LocalInferenceError("OpenVINO VLMPipeline is not loaded.")
                    import openvino as ov
                    import numpy as np

                    img_np = np.array(pil_image)
                    ov_tensor = ov.Tensor(img_np)
                    system_prompt = "You are a UI visual parser. Locate UI elements on screen and respond ONLY with a raw JSON array: [{\"label\": \"...\", \"box_2d\": [ymin, xmin, ymax, xmax], \"type\": \"...\"}]. Do not output markdown blocks or conversational text."
                    full_prompt = f"{system_prompt}\n\n{prompt}"

                    raw_output = str(self.vision_pipeline.generate(full_prompt, image=ov_tensor, max_new_tokens=512)).strip()
                    latency = time.time() - start_time
                    logger.info(f"[LocalModelEngine] analyze_image succeeded | Latency: {latency:.4f}s")
                    return self._parse_vision_output(raw_output)
                except Exception as exc:
                    logger.error(f"[LocalModelEngine] OpenVINO analyze_image failed: {exc}")
                    raise LocalInferenceError(f"OpenVINO vision analysis failed: {exc}", root_cause=exc)

            # PyTorch fallback
            torch = _import_torch()
            try:
                messages = [
                    {
                        "role": "system",
                        "content": "You are a UI visual parser. Respond with JSON array of UI elements."
                    },
                    {
                        "role": "user",
                        "content": [
                            {"type": "image", "image": pil_image},
                            {"type": "text", "text": prompt},
                        ],
                    }
                ]

                text_prompt = self._pt_processor.apply_chat_template(
                    messages, tokenize=False, add_generation_prompt=True
                )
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
                latency = time.time() - start_time
                logger.info(f"[LocalModelEngine] analyze_image PyTorch succeeded | Latency: {latency:.4f}s")
                return self._parse_vision_output(raw_output)

            except Exception as exc:
                raise LocalInferenceError(
                    f"analyze_image failed: {exc}",
                    user_message="Local vision analysis failed.",
                    root_cause=exc,
                )

    # ── Output Parsing ──────────────────────────────────────────────────

    @staticmethod
    def _parse_vision_output(raw: str) -> Dict[str, Any]:
        """Multi-stage JSON extraction for VL model output."""
        output_text = str(raw or "").strip()
        if not output_text:
            logger.warning("[LocalModelEngine] Vision output text is empty.")
            return {"elements": [], "raw_output": "", "parse_error": True}

        parsed = extract_json_from_vl(output_text)
        if parsed is None:
            logger.warning("[LocalModelEngine] Could not parse JSON from vision output — returning raw.")
            return {"raw_output": output_text, "elements": [], "parse_error": True}

        if isinstance(parsed, dict):
            return parsed
        elif isinstance(parsed, list):
            return {"elements": parsed, "raw_output": output_text}

        return {"raw_output": output_text, "elements": [], "parse_error": True}

    # ── Legacy Compatibility / Status Methods ─────────────────────────

    def switch_profile(self, profile_name: str) -> None:
        """Legacy compatibility wrapper — active model is Qwen2.5-VL-7B-int4."""
        if profile_name == "CLOUD_ONLY":
            with self._lock:
                self._state = LocalModelEngineState.FAILED
                self._is_local_available = False
                self._unload_models()
                logger.info("[LocalModelEngine] CLOUD_ONLY selected — local engine disabled.")
            return

        logger.info(f"[LocalModelEngine] Active local model fixed to {MODEL_NAME}.")
        self.load_models()

    def load_profile_async(self, profile_name: str) -> None:
        """Background initialization helper."""
        if profile_name == "CLOUD_ONLY":
            with self._lock:
                self._state = LocalModelEngineState.FAILED
                self._is_local_available = False
                self._unload_models()
                logger.info("[LocalModelEngine] CLOUD_ONLY profile selected — local engine disabled.")
            return

        with self._lock:
            self._state = LocalModelEngineState.LOADING

        def _worker():
            try:
                self.load_models()
                with self._lock:
                    self._state = LocalModelEngineState.READY
                from core.event_bus import get_event_bus
                get_event_bus().publish("local_model_ready", {"profile": MODEL_NAME, "state": "READY"})
            except Exception as exc:
                with self._lock:
                    self._state = LocalModelEngineState.FAILED
                    self._is_local_available = False
                logger.error(f"[LocalModelEngine] Background model loading failed: {exc}")

        t = threading.Thread(target=_worker, name="LocalModelLoaderThread", daemon=True)
        t.start()

    def get_status(self) -> Dict[str, Any]:
        """Returns diagnostic dict for health checks / UI display."""
        status: Dict[str, Any] = {
            "profile": self._model_name,
            "type": "unified",
            "device": self.device,
            "loaded": self._models_loaded,
            "state": self._state,
            "fallback_enabled": self._fallback_enabled,
        }
        try:
            torch = _import_torch()
            if torch.cuda.is_available():
                status["gpu_name"] = torch.cuda.get_device_name(0)
        except Exception:
            status["gpu_info"] = "unavailable"
        return status


# ---------------------------------------------------------------------------
# Singleton Access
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


def extract_json_from_vl(output_text: str):
    parsed = parse_robust_json(output_text)
    if parsed is not None:
        return parsed
    boxes = re.findall(r'\((\d+),(\d+),(\d+),(\d+)\)', str(output_text or ""))
    if boxes:
        return [{"box_2d": [int(b[0]), int(b[1]), int(b[2]), int(b[3])]} for b in boxes]
    return None
