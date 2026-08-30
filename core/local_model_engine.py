"""
Local Model Engine — singleton runtime for on-device Qwen 2.5 inference.

Loads a model profile from config/models_config.json and exposes two
high-level APIs:

  generate_plan(prompt, system_prompt)   → text reasoning (planner model)
  analyze_image(image, prompt)           → visual UI grounding (VL model)

Profile types:
  "split"   — separate text-only planner + vision-language model
  "unified" — single VL model handles both text and vision tasks

GPU memory management:
  • Attempts CUDA first (or whatever ``device`` is configured).
  • On torch.cuda.OutOfMemoryError, clears the cache and retries on CPU
    if ``fallback_enabled`` is true, otherwise raises LocalInferenceError.
  • Any other unrecoverable error also raises LocalInferenceError so the
    LLM router can cascade to the cloud provider.
"""

import gc
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional, Union

from PIL import Image

from logs.logger import logger
from core.exceptions import LocalInferenceError

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "models_config.json",
)


# ---------------------------------------------------------------------------
# Configuration loader
# ---------------------------------------------------------------------------

def _load_config() -> Dict[str, Any]:
    """Reads and validates *config/models_config.json*."""
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except FileNotFoundError:
        raise LocalInferenceError(
            f"Model config not found at {_CONFIG_PATH}",
            user_message="Local model configuration is missing.",
        )
    except json.JSONDecodeError as exc:
        raise LocalInferenceError(
            f"Invalid JSON in model config: {exc}",
            user_message="Local model configuration is corrupt.",
        )

    profile_name = cfg.get("active_profile")
    profiles = cfg.get("profiles", {})
    if profile_name != "AUTO" and profile_name not in profiles:
        raise LocalInferenceError(
            f"Active profile '{profile_name}' not found in config.",
            user_message="Selected model profile does not exist.",
        )
    return cfg


# ---------------------------------------------------------------------------
# Lazy-import helpers (torch / transformers may not be installed yet)
# ---------------------------------------------------------------------------

def _import_torch():
    """Lazily imports PyTorch to avoid top-level import cost."""
    try:
        import torch
        return torch
    except ImportError as exc:
        raise LocalInferenceError(
            "PyTorch is not installed.",
            user_message="Local inference requires PyTorch. Install it with: pip install torch",
            root_cause=exc,
        )


def _import_transformers():
    """Lazily imports Hugging Face transformers."""
    try:
        from transformers import AutoModelForCausalLM, AutoTokenizer, AutoProcessor
        return AutoModelForCausalLM, AutoTokenizer, AutoProcessor
    except ImportError as exc:
        raise LocalInferenceError(
            "Transformers library is not installed.",
            user_message="Local inference requires transformers. Install it with: pip install transformers",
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
# LocalModelEngine
# ---------------------------------------------------------------------------

class LocalModelEngine:
    """
    Thread-safe singleton that manages local Qwen 2.5 model loading and
    inference for both text planning and visual grounding (supporting OpenVINO & PyTorch).
    """

    def __init__(self):
        self._config: Dict[str, Any] = _load_config()
        
        # Enforce dynamic RAM/VRAM-aware profile selection
        from core.hardware_inspector import resolve_optimal_profile
        self._profile_name: str = resolve_optimal_profile(self._config)
        self._profile: Dict[str, Any] = self._config["profiles"][self._profile_name]
        
        self._device: str = self._config.get("device", "auto")
        self._fallback_enabled: bool = self._config.get("fallback_enabled", True)

        # Model / tokenizer / processor slots (lazy-loaded)
        self._planner_model = None
        self._planner_tokenizer = None
        self._vision_model = None
        self._vision_processor = None
        self._ov_planner_pipe = None
        self._ov_vision_pipe = None
        self._use_openvino = False

        self._lock = threading.Lock()
        self._models_loaded = False
        self._is_local_available = True

        logger.info(
            f"[LocalModelEngine] Created — resolved_profile='{self._profile_name}', "
            f"type='{self._profile['type']}', device='{self._device}'"
        )

    # ── property helpers ────────────────────────────────────────────────

    @property
    def profile_name(self) -> str:
        return self._profile_name

    @property
    def profile_type(self) -> str:
        return self._profile["type"]

    @property
    def device(self) -> str:
        return self._device

    @property
    def is_loaded(self) -> bool:
        return self._models_loaded

    # ── Model loading ───────────────────────────────────────────────────

    def load_models(self) -> None:
        """
        Loads the models defined by the active profile. Safe to call
        multiple times — subsequent calls are no-ops.
        Resolves optimal profile dynamically before allocating weights.
        """
        if self._models_loaded:
            return

        if not self._is_local_available:
            raise LocalInferenceError(
                "Local model engine is disabled due to previous load failures.",
                user_message="Local models are unavailable.",
            )

        with self._lock:
            if self._models_loaded:
                return

            ov_genai, ov = _import_openvino_genai()

            step_down_map = {
                "HEAVY_14B": "BALANCED_7B",
                "BALANCED_7B": "UNIFIED_7B_VL",
                "UNIFIED_7B_VL": "ECO_3B",
                "ECO_3B": None
            }

            while not self._models_loaded:
                profile_type = self._profile["type"]

                # 1. Primary: Try OpenVINO GenAI loader for on-device int4 models
                if ov_genai is not None:
                    try:
                        gc.collect()
                        target_ov_device = "CPU"
                        ov_cache_dir = os.path.abspath("./cache/openvino")
                        os.makedirs(ov_cache_dir, exist_ok=True)
                        if ov is not None:
                            try:
                                core_devices = ov.Core().available_devices
                                if "GPU" in core_devices:
                                    target_ov_device = "GPU"
                                elif "NPU" in core_devices:
                                    target_ov_device = "NPU"
                                ov.Core().set_property({"CACHE_DIR": ov_cache_dir})
                            except Exception as dev_err:
                                logger.warning(f"[LocalModelEngine] Could not set OpenVINO cache or inspect devices: {dev_err}")

                        logger.info(f"[LocalModelEngine] Selected OpenVINO device: '{target_ov_device}' (cache: {ov_cache_dir})")


                        if profile_type == "split":
                            planner_path = self._profile["planner_model"]
                            vision_path = self._profile["vision_model"]
                            if os.path.exists(planner_path) and os.path.exists(vision_path):
                                logger.info(f"[LocalModelEngine] Loading OpenVINO LLMPipeline on '{target_ov_device}' from '{planner_path}'...")
                                self._ov_planner_pipe = ov_genai.LLMPipeline(planner_path, target_ov_device)
                                logger.info(f"[LocalModelEngine] Loading OpenVINO VLMPipeline on '{target_ov_device}' from '{vision_path}'...")
                                self._ov_vision_pipe = ov_genai.VLMPipeline(vision_path, target_ov_device)
                                self._use_openvino = True
                                self._models_loaded = True
                                logger.info(f"[LocalModelEngine] OpenVINO GenAI models loaded successfully for profile '{self._profile_name}' on '{target_ov_device}'.")
                                return
                        elif profile_type == "unified":
                            model_path = self._profile["unified_model"]
                            if os.path.exists(model_path):
                                logger.info(f"[LocalModelEngine] Loading OpenVINO unified VLMPipeline on '{target_ov_device}' from '{model_path}'...")
                                self._ov_vision_pipe = ov_genai.VLMPipeline(model_path, target_ov_device)
                                try:
                                    self._ov_planner_pipe = ov_genai.LLMPipeline(model_path, target_ov_device)
                                except Exception:
                                    self._ov_planner_pipe = None
                                self._use_openvino = True
                                self._models_loaded = True
                                logger.info(f"[LocalModelEngine] OpenVINO GenAI unified model loaded successfully for profile '{self._profile_name}' on '{target_ov_device}'.")
                                return
                    except Exception as ov_exc:
                        logger.warning(f"[LocalModelEngine] OpenVINO loading failed for profile '{self._profile_name}': {ov_exc}. Falling back to PyTorch...")


                # 2. Secondary Fallback: PyTorch / Transformers loader
                torch = _import_torch()
                AutoModelForCausalLM, AutoTokenizer, AutoProcessor = _import_transformers()
                target_device = self._resolve_device(torch)

                try:
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    gc.collect()

                    if profile_type == "split":
                        self._load_split_models(
                            torch, AutoModelForCausalLM, AutoTokenizer, AutoProcessor, target_device
                        )
                    elif profile_type == "unified":
                        self._load_unified_model(
                            torch, AutoModelForCausalLM, AutoTokenizer, AutoProcessor, target_device
                        )
                    else:
                        raise LocalInferenceError(
                            f"Unknown profile type: '{profile_type}'",
                            user_message="Model profile has an invalid type.",
                        )
                    self._models_loaded = True
                    logger.info(
                        f"[LocalModelEngine] Models loaded successfully on '{target_device}' using profile '{self._profile_name}'."
                    )
                except (torch.cuda.OutOfMemoryError, MemoryError) as oom_exc:
                    logger.warning(
                        f"[LocalModelEngine] OOM/MemoryError occurred loading '{self._profile_name}': {oom_exc}"
                    )
                    self._unload_models()
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    gc.collect()

                    next_profile = step_down_map.get(self._profile_name)
                    if next_profile:
                        logger.warning(
                            f"[LocalModelEngine] Stepping down from '{self._profile_name}' to next smaller profile '{next_profile}' due to load failure."
                        )
                        self._profile_name = next_profile
                        self._profile = self._config["profiles"][next_profile]
                    else:
                        self._is_local_available = False
                        logger.error(
                            "[LocalModelEngine] All local profiles failed to load due to OOM. Marking engine as unavailable."
                        )
                        raise LocalInferenceError(
                            "Failed to allocate memory for any local model profile.",
                            user_message="Local models are unavailable because they exceeded system memory limitations.",
                            root_cause=oom_exc,
                        )
                except LocalInferenceError:
                    raise
                except Exception as exc:
                    raise LocalInferenceError(
                        f"Failed to load models: {exc}",
                        user_message="Could not load the local AI models.",
                        root_cause=exc,
                    )

    def _resolve_device(self, torch) -> str:
        """Returns the actual device string, falling back if CUDA is unavailable."""
        device_conf = self._device
        if device_conf == "auto":
            if torch.cuda.is_available():
                return "cuda"
            return "cpu"
        elif device_conf == "cuda" and not torch.cuda.is_available():
            if self._fallback_enabled:
                logger.warning(
                    "[LocalModelEngine] CUDA requested but unavailable — falling back to CPU."
                )
                return "cpu"
            raise LocalInferenceError(
                "CUDA device requested but not available and fallback is disabled.",
                user_message="GPU is not available and CPU fallback is disabled.",
            )
        return device_conf

    def _load_split_models(self, torch, AutoModelForCausalLM, AutoTokenizer, AutoProcessor, device: str):
        """Loads separate planner (text-only) and vision models."""
        planner_path = self._profile["planner_model"]
        vision_path = self._profile["vision_model"]

        logger.info(f"[LocalModelEngine] Loading planner model from '{planner_path}' ...")
        self._planner_tokenizer = AutoTokenizer.from_pretrained(
            planner_path, trust_remote_code=True
        )
        self._planner_model = AutoModelForCausalLM.from_pretrained(
            planner_path,
            torch_dtype=torch.float16 if device == "cuda" else torch.float32,
            device_map=device if device == "cuda" else None,
            trust_remote_code=True,
        )
        if device != "cuda":
            self._planner_model = self._planner_model.to(device)
        self._planner_model.eval()

        logger.info(f"[LocalModelEngine] Loading vision model from '{vision_path}' ...")
        self._vision_processor = AutoProcessor.from_pretrained(
            vision_path, trust_remote_code=True
        )
        self._vision_model = AutoModelForCausalLM.from_pretrained(
            vision_path,
            torch_dtype=torch.float16 if device == "cuda" else torch.float32,
            device_map=device if device == "cuda" else None,
            trust_remote_code=True,
        )
        if device != "cuda":
            self._vision_model = self._vision_model.to(device)
        self._vision_model.eval()

    def _load_unified_model(self, torch, AutoModelForCausalLM, AutoTokenizer, AutoProcessor, device: str):
        """Loads a single VL model that handles both text and vision tasks."""
        model_path = self._profile["unified_model"]

        logger.info(f"[LocalModelEngine] Loading unified VL model from '{model_path}' ...")
        self._vision_processor = AutoProcessor.from_pretrained(
            model_path, trust_remote_code=True
        )
        self._planner_tokenizer = self._vision_processor.tokenizer if hasattr(
            self._vision_processor, "tokenizer"
        ) else AutoTokenizer.from_pretrained(model_path, trust_remote_code=True)

        self._vision_model = AutoModelForCausalLM.from_pretrained(
            model_path,
            torch_dtype=torch.float16 if device == "cuda" else torch.float32,
            device_map=device if device == "cuda" else None,
            trust_remote_code=True,
        )
        if device != "cuda":
            self._vision_model = self._vision_model.to(device)
        self._vision_model.eval()

        # In unified mode the planner and vision model are the same instance.
        self._planner_model = self._vision_model

    # ── GPU memory management ───────────────────────────────────────────

    def _handle_oom(self, torch) -> None:
        """Clears GPU caches. Raises LocalInferenceError regardless."""
        logger.error("[LocalModelEngine] CUDA Out-Of-Memory detected. Clearing GPU cache ...")
        self._unload_models()
        torch.cuda.empty_cache()
        gc.collect()

        if self._fallback_enabled:
            logger.warning("[LocalModelEngine] Retrying on CPU after OOM ...")
            self._device = "cpu"
            try:
                self.load_models()
                return
            except Exception as retry_exc:
                raise LocalInferenceError(
                    f"CPU fallback also failed after CUDA OOM: {retry_exc}",
                    user_message="GPU ran out of memory and CPU fallback failed.",
                    root_cause=retry_exc,
                )

        raise LocalInferenceError(
            "CUDA OOM and fallback is disabled.",
            user_message="GPU ran out of memory. Enable fallback or try a smaller profile.",
        )

    def _unload_models(self) -> None:
        """Releases all model references so GC can reclaim VRAM."""
        self._planner_model = None
        self._planner_tokenizer = None
        self._vision_model = None
        self._vision_processor = None
        self._models_loaded = False
        gc.collect()

    # ── Public inference APIs ───────────────────────────────────────────

    def generate_plan(
        self,
        prompt: str,
        system_prompt: str = "You are a helpful assistant.",
    ) -> str:
        """
        Text reasoning using the planner model (or unified model).
        Returns the raw generated text.
        """
        if not self._is_local_available:
            raise LocalInferenceError(
                "Local model engine is marked as unavailable.",
                user_message="Local models are unavailable.",
            )

        self.load_models()  # no-op if already loaded

        if self._use_openvino:
            try:
                pipe = self._ov_planner_pipe or self._ov_vision_pipe
                if not pipe:
                    raise LocalInferenceError("OpenVINO pipeline is not loaded.")
                full_prompt = f"{system_prompt}\n\n{prompt}"
                raw_res = str(pipe.generate(full_prompt, max_new_tokens=128)).strip()
                logger.info(f"[LocalModelEngine] OpenVINO generate_plan succeeded via profile '{self._profile_name}'.")
                return raw_res
            except Exception as exc:
                logger.error(f"[LocalModelEngine] OpenVINO generate_plan failed: {exc}")
                raise LocalInferenceError(f"OpenVINO text generation failed: {exc}", root_cause=exc)


        torch = _import_torch()

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ]

        try:
            text = self._planner_tokenizer.apply_chat_template(
                messages, tokenize=False, add_generation_prompt=True
            )
            inputs = self._planner_tokenizer(
                text, return_tensors="pt"
            ).to(self._planner_model.device)

            with torch.no_grad():
                output_ids = self._planner_model.generate(
                    **inputs,
                    max_new_tokens=2048,
                    do_sample=True,
                    temperature=0.7,
                    top_p=0.9,
                )

            generated_ids = output_ids[0][inputs["input_ids"].shape[-1]:]
            result = self._planner_tokenizer.decode(
                generated_ids, skip_special_tokens=True
            ).strip()

            logger.info(
                f"[LocalModelEngine] generate_plan — "
                f"input_tokens={inputs['input_ids'].shape[-1]}, "
                f"output_tokens={len(generated_ids)}, "
                f"device={self._device}"
            )
            return result

        except torch.cuda.OutOfMemoryError:
            self._handle_oom(torch)
            return self.generate_plan(prompt, system_prompt)

        except LocalInferenceError:
            raise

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
        Visual UI grounding via the vision model (or unified model).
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

        if self._use_openvino:
            try:
                pipe = self._ov_vision_pipe
                if not pipe:
                    raise LocalInferenceError("OpenVINO VLMPipeline is not loaded.")
                import openvino as ov
                import numpy as np
                img_np = np.array(pil_image)
                ov_tensor = ov.Tensor(img_np)
                system_prompt = "You are a UI visual parser. Locate UI elements on screen and respond ONLY with a raw JSON array: [{\"label\": \"...\", \"box_2d\": [ymin, xmin, ymax, xmax], \"type\": \"...\"}]. Do not output markdown blocks or conversational text."
                full_prompt = f"{system_prompt}\n\n{prompt}"
                raw_output = str(pipe.generate(full_prompt, image=ov_tensor, max_new_tokens=128)).strip()
                logger.info(f"[LocalModelEngine] OpenVINO analyze_image succeeded via profile '{self._profile_name}'.")
                return self._parse_vision_output(raw_output)
            except Exception as exc:
                logger.error(f"[LocalModelEngine] OpenVINO analyze_image failed: {exc}")
                raise LocalInferenceError(f"OpenVINO vision analysis failed: {exc}", root_cause=exc)


        torch = _import_torch()
        try:
            # Build a multimodal prompt for Qwen2.5-VL style models.
            messages = [
                {
                    "role": "system",
                    "content": "You are a UI visual parser. Locate UI elements on screen and respond ONLY with a raw JSON array: [{\"label\": \"...\", \"box_2d\": [ymin, xmin, ymax, xmax], \"type\": \"...\"}]. Do not output markdown blocks or conversational text."
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "image", "image": pil_image},
                        {"type": "text", "text": prompt},
                    ],
                }
            ]

            text_prompt = self._vision_processor.apply_chat_template(
                messages, tokenize=False, add_generation_prompt=True
            )
            inputs = self._vision_processor(
                text=[text_prompt],
                images=[pil_image],
                return_tensors="pt",
                padding=True,
            ).to(self._vision_model.device)

            with torch.no_grad():
                output_ids = self._vision_model.generate(
                    **inputs,
                    max_new_tokens=1024,
                    do_sample=False,
                )

            # Decode — strip input tokens from the output.
            input_len = inputs["input_ids"].shape[-1]
            generated_ids = output_ids[0][input_len:]
            raw_output = self._vision_processor.decode(
                generated_ids, skip_special_tokens=True
            ).strip()

            logger.info(
                f"[LocalModelEngine] analyze_image — "
                f"output_tokens={len(generated_ids)}, device={self._device}"
            )

            # Attempt to parse JSON from the model output.
            return self._parse_vision_output(raw_output)

        except torch.cuda.OutOfMemoryError:
            self._handle_oom(torch)
            return self.analyze_image(image_path_or_pil, prompt)

        except LocalInferenceError:
            raise

        except Exception as exc:
            raise LocalInferenceError(
                f"analyze_image failed: {exc}",
                user_message="Local vision analysis failed.",
                root_cause=exc,
            )

    # ── Output parsing ──────────────────────────────────────────────────

    @staticmethod
    def _parse_vision_output(raw: str) -> Dict[str, Any]:
        """
        Multi-stage JSON extraction for VL model output:
        1. Direct json.loads
        2. Markdown code block ```(json)? ... ```
        3. Bracketed array or object regex ([...] or {...})
        4. Qwen-VL coordinate tags <|box_start|>(y1,x1,y2,x2)<|box_end|>
        """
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




    # ── Profile management ──────────────────────────────────────────────

    def switch_profile(self, profile_name: str) -> None:
        """
        Hot-swaps the active model profile.  Unloads current models and
        loads the new profile's models (with dynamic memory constraints checked).
        """
        config = _load_config()
        # Temporarily override active_profile so resolve_optimal_profile parses the target
        config["active_profile"] = profile_name

        from core.hardware_inspector import resolve_optimal_profile
        resolved_name = resolve_optimal_profile(config)

        with self._lock:
            logger.info(f"[LocalModelEngine] Switching profile: {self._profile_name} → {resolved_name}")
            self._unload_models()

            torch = _import_torch()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            gc.collect()

            self._profile_name = resolved_name
            self._profile = config["profiles"][resolved_name]
            self._device = config.get("device", "auto")
            self._fallback_enabled = config.get("fallback_enabled", True)

        # Reload with resolved profile
        self.load_models()

    def get_status(self) -> Dict[str, Any]:
        """Returns a diagnostic dict for health checks / UI display."""
        status: Dict[str, Any] = {
            "profile": self._profile_name,
            "type": self._profile["type"],
            "device": self._device,
            "loaded": self._models_loaded,
            "fallback_enabled": self._fallback_enabled,
        }

        try:
            torch = _import_torch()
            if torch.cuda.is_available():
                status["gpu_name"] = torch.cuda.get_device_name(0)
                status["gpu_memory_allocated_mb"] = round(
                    torch.cuda.memory_allocated(0) / 1024 / 1024, 1
                )
                status["gpu_memory_reserved_mb"] = round(
                    torch.cuda.memory_reserved(0) / 1024 / 1024, 1
                )
        except Exception:
            status["gpu_info"] = "unavailable"

        return status


# ---------------------------------------------------------------------------
# Singleton access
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
    import re, json
    # 1. Try direct parse
    try:
        return json.loads(output_text.strip())
    except Exception:
        pass
    # 2. Extract markdown code blocks ```json ... ``` or ``` ... ```
    block_match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', output_text)
    if block_match:
        try:
            return json.loads(block_match.group(1).strip())
        except Exception:
            pass
    # 3. Extract bracketed array or object substrings [ ... ] or { ... }
    json_match = re.search(r'(\[[\s\S]*\]|\{[\s\S]*\})', output_text)
    if json_match:
        try:
            return json.loads(json_match.group(1).strip())
        except Exception:
            pass
    # 4. Fallback: Parse Qwen-VL coordinate tags <|box_start|>(y1,x1,y2,x2)<|box_end|>
    boxes = re.findall(r'\((\d+),(\d+),(\d+),(\d+)\)', output_text)
    if boxes:
        return [{"box_2d": [int(b[0]), int(b[1]), int(b[2]), int(b[3])]} for b in boxes]
    return None
