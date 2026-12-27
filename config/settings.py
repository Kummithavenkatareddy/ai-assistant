import os
import json

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    if os.getenv("TESTING", "").strip() != "1":
        from dotenv import load_dotenv
        _env_file = os.path.join(BASE_DIR, ".env")
        if os.path.isfile(_env_file):
            load_dotenv(dotenv_path=_env_file)
        else:
            load_dotenv()
except ImportError:
    pass

LOG_DIR = os.path.join(BASE_DIR, 'logs')
CONFIG_DIR = os.path.dirname(os.path.abspath(__file__))

# Whisper & STT configuration
WHISPER_MODEL_SIZE = os.getenv("STT_MODEL_SIZE", "large-v3")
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


def detect_stt_hardware() -> dict:
    """
    Detects physical host hardware devices available for STT inference.
    Returns:
        dict with keys:
            openvino_available: bool
            openvino_devices: list[str] (e.g. ['CPU', 'GPU', 'NPU'])
            has_npu: bool
            has_gpu: bool
            has_cpu: bool
            cuda_available: bool
    """
    ov_avail = False
    ov_devs = []
    try:
        import openvino as ov
        core = ov.Core()
        ov_devs = list(core.available_devices)
        ov_avail = True
    except Exception:
        pass

    has_npu = "NPU" in ov_devs
    has_gpu = "GPU" in ov_devs
    has_cpu = "CPU" in ov_devs

    has_cuda = False
    try:
        import torch
        has_cuda = torch.cuda.is_available()
    except Exception:
        pass

    return {
        "openvino_available": ov_avail,
        "openvino_devices": ov_devs,
        "has_npu": has_npu,
        "has_gpu": has_gpu,
        "has_cpu": has_cpu,
        "cuda_available": has_cuda,
    }


def resolve_effective_stt_config(settings_dict: dict = None) -> dict:
    """
    Authoritative resolution of effective STT runtime configuration.
    MUST be called BEFORE any STT provider or model instance is loaded.
    
    Evaluates:
      1. Environment variables (STT_PROVIDER, STT_DEVICE, STT_MODEL)
      2. settings.json "stt" dictionary
      3. Hardware detection if provider or device is "AUTO"
      
    Returns a normalized, validated dictionary:
      {
         "provider": "OPENVINO" | "FASTER_WHISPER" | "SARVAM" | "REMOTE_ENDPOINT",
         "device": "NPU" | "GPU" | "CPU" | "CLOUD" | "REMOTE",
         "model": "large-v3",
         "openvino_model_path": "...",
         "openvino_cache_dir": "...",
         "enable_cache": bool,
         "fallback_devices": ["GPU", "CPU"],
         "fallback_to_cpu": bool,
         "compute_type": "int8",
         "beam_size": int,
         "language": "en",
         ...
      }
    """
    if settings_dict is None:
        settings_dict = load_settings()
    
    stt_cfg = settings_dict.get("stt", {}) if isinstance(settings_dict, dict) else {}
    
    raw_provider = os.getenv("SAM_STT_PROVIDER") or os.getenv("STT_PROVIDER") or stt_cfg.get("provider", "openvino")
    raw_provider = str(raw_provider).strip().upper()
    
    raw_device = os.getenv("SAM_STT_DEVICE") or os.getenv("STT_DEVICE") or stt_cfg.get("device", "NPU")
    raw_device = str(raw_device).strip().upper()
    
    model = (
        os.getenv("SAM_STT_MODEL")
        or os.getenv("STT_MODEL_SIZE")
        or os.getenv("STT_MODEL")
        or stt_cfg.get("model", "large-v3")
    )
    
    # 1. Hardware resolution if AUTO is requested
    hw = detect_stt_hardware()
    ov_devs = hw.get("openvino_devices", [])
    ov_avail = hw.get("openvino_available", False) or len(ov_devs) > 0
    has_npu = hw.get("has_npu", False) or "NPU" in ov_devs
    has_gpu = hw.get("has_gpu", False) or "GPU" in ov_devs
    has_cpu = hw.get("has_cpu", False) or "CPU" in ov_devs
    
    if raw_provider in ("AUTO", "DETECT"):
        if ov_avail and has_npu:
            effective_provider = "OPENVINO"
            effective_device = "NPU"
        elif ov_avail and has_gpu:
            effective_provider = "OPENVINO"
            effective_device = "GPU"
        elif ov_avail and has_cpu:
            effective_provider = "OPENVINO"
            effective_device = "CPU"
        else:
            effective_provider = "FASTER_WHISPER"
            effective_device = "CPU"
    else:
        # Normalize provider name
        if raw_provider in ("OPENVINO", "OPENVINO_GENAI", "OPENVINO_NPU", "OPENVINO_GPU", "OPENVINO_CPU"):
            effective_provider = "OPENVINO"
            if "GPU" in raw_provider:
                effective_device = "GPU"
            elif "CPU" in raw_provider:
                effective_device = "CPU"
            elif raw_device in ("AUTO", "NPU", "GPU", "CPU"):
                if raw_device == "AUTO":
                    if ov_avail and has_npu:
                        effective_device = "NPU"
                    elif ov_avail and has_gpu:
                        effective_device = "GPU"
                    else:
                        effective_provider = "FASTER_WHISPER"
                        effective_device = "cpu"
                else:
                    effective_device = raw_device
            else:
                effective_device = "NPU"
        elif raw_provider in ("FASTER_WHISPER", "FASTERWHISPER", "LOCAL", "CTYPE2", "CTRANSLATE2"):
            effective_provider = "FASTER_WHISPER"
            effective_device = "CPU"
        elif raw_provider in ("SARVAM", "SARVAM_STT"):
            effective_provider = "SARVAM"
            effective_device = "CLOUD"
        elif raw_provider in ("REMOTE_ENDPOINT", "REMOTE", "ENDPOINT", "OPENAI"):
            effective_provider = "REMOTE_ENDPOINT"
            effective_device = "REMOTE"
        else:
            effective_provider = "OPENVINO" if ov_avail else "FASTER_WHISPER"
            effective_device = "NPU" if has_npu else "CPU"

    # Resolve paths & options
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_ov_model = os.path.join(project_root, "models", "stt", "openvino-whisper-large-v3-int8")
    default_cache = os.path.join(project_root, "models", "cache", "openvino")

    ov_model_path = (
        os.getenv("SAM_OPENVINO_MODEL_PATH")
        or os.getenv("OPENVINO_MODEL_PATH")
        or stt_cfg.get("openvino_model_path", default_ov_model)
    )
    ov_cache_dir = (
        os.getenv("SAM_STT_CACHE_DIR")
        or os.getenv("OPENVINO_CACHE_DIR")
        or stt_cfg.get("openvino_cache_dir", default_cache)
    )
    
    enable_cache_env = os.getenv("SAM_STT_ENABLE_CACHE") or os.getenv("STT_ENABLE_CACHE")
    if enable_cache_env is not None:
        enable_cache_val = enable_cache_env.strip().lower() in ("true", "1", "yes")
    else:
        enable_cache_val = bool(stt_cfg.get("enable_cache", True))

    resolved = {
        "provider": effective_provider,
        "device": effective_device,
        "model": str(model).strip(),
        "openvino_model_path": ov_model_path,
        "openvino_cache_dir": ov_cache_dir,
        "enable_cache": enable_cache_val,
        "fallback_devices": stt_cfg.get("fallback_devices", ["GPU", "CPU"]),
        "fallback_to_cpu": bool(stt_cfg.get("fallback_to_cpu", True)),
        "compute_type": stt_cfg.get("compute_type", "int8"),
        "beam_size": int(stt_cfg.get("beam_size", 3)),
        "language": stt_cfg.get("language", "en"),
        "vad_filter": bool(stt_cfg.get("vad_filter", True)),
        "no_speech_threshold": float(stt_cfg.get("no_speech_threshold", 0.6)),
        "log_prob_threshold": float(stt_cfg.get("log_prob_threshold", -1.0)),
        "compression_ratio_threshold": float(stt_cfg.get("compression_ratio_threshold", 2.4)),
        "initial_prompt": stt_cfg.get(
            "initial_prompt",
            "Sam, open Spotify, play songs, Chrome, YouTube, search, Windows, start, pause, stop, WhatsApp, message."
        ),
        "min_silence_ms": int(stt_cfg.get("min_silence_ms", 800)),
        "min_speech_duration_ms": int(stt_cfg.get("min_speech_duration_ms", 250)),
        "max_turn_duration_sec": float(stt_cfg.get("max_turn_duration_sec", 10.0)),
    }
    return resolved


def get_stt_provider() -> str:
    """Returns resolved effective STT provider (OPENVINO, FASTER_WHISPER, SARVAM, REMOTE_ENDPOINT)."""
    return resolve_effective_stt_config().get("provider", "OPENVINO")


def get_stt_model() -> str:
    """Returns configured STT model size/name (defaults to large-v3)."""
    return resolve_effective_stt_config().get("model", "large-v3")



def get_voice_mode() -> str:
    """
    Returns legacy voice chunking mode ('streaming' or 'batch').
    Default is 'streaming'.
    """
    env_chunk = os.getenv("SAM_VOICE_CHUNK_MODE")
    if env_chunk:
        return "batch" if env_chunk.strip().lower() == "batch" else "streaming"
    env_val = os.getenv("SAM_VOICE_MODE", "")
    if env_val.strip().lower() in ("batch", "streaming"):
        return env_val.strip().lower()
    cfg = load_settings().get("voice", {})
    mode_val = cfg.get("chunk_mode", cfg.get("mode", "streaming"))
    return "batch" if str(mode_val).strip().lower() == "batch" else "streaming"


def get_voice_provider() -> str:
    """
    Returns the authoritative active voice provider ('LOCAL', 'GEMINI', or 'SARVAM').
    Defaults to 'LOCAL'.
    Independent of LLM provider selection.
    Evaluates:
      1. SAM_VOICE_PROVIDER
      2. SAM_VOICE_PIPELINE (if explicitly 'LOCAL' -> 'LOCAL', if 'CLOUD' -> checks provider or 'GEMINI')
      3. SAM_VOICE_ENGINE (GEMINI_LIVE / CLOUD -> GEMINI)
      4. SAM_VOICE_MODE
      5. settings.json voice.provider / voice.pipeline / voice.engine / voice.mode
    Raises ValueError on invalid values.
    """
    raw = os.getenv("SAM_VOICE_PROVIDER")
    if not raw:
        pipe = os.getenv("SAM_VOICE_PIPELINE")
        if pipe:
            p_up = pipe.strip().upper()
            if p_up == "LOCAL":
                return "LOCAL"
            elif p_up in ("CLOUD", "LIVE", "GEMINI_LIVE"):
                return "GEMINI"
            elif p_up in ("GEMINI", "SARVAM"):
                return p_up
            else:
                raise ValueError(f"Invalid voice pipeline: '{pipe}'. Expected 'LOCAL', 'GEMINI', or 'SARVAM'.")
        raw = os.getenv("SAM_VOICE_ENGINE")
    if not raw:
        raw = os.getenv("SAM_VOICE_MODE")
    if not raw:
        v_cfg = load_settings().get("voice", {})
        raw = v_cfg.get("provider") or v_cfg.get("pipeline") or v_cfg.get("engine") or v_cfg.get("mode")

    val_str = str(raw or "LOCAL").strip().upper()
    if val_str in ("CLOUD", "LIVE", "GEMINI_LIVE"):
        val_str = "GEMINI"

    if val_str not in ("LOCAL", "GEMINI", "SARVAM"):
        raise ValueError(f"Invalid voice pipeline: '{val_str}'. Expected 'LOCAL', 'GEMINI', or 'SARVAM'.")
    return val_str


def get_voice_engine() -> str:
    """
    Backward-compatible alias returning 'LOCAL', 'GEMINI_LIVE', or 'SARVAM'.
    """
    provider = get_voice_provider()
    if provider == "GEMINI":
        return "GEMINI_LIVE"
    return provider


def get_voice_pipeline() -> str:
    """
    Returns active voice pipeline ('LOCAL' or 'CLOUD').
    Defaults to 'LOCAL'.
    """
    pipe = os.getenv("SAM_VOICE_PIPELINE")
    if pipe and pipe.strip().upper() not in ("LOCAL", "CLOUD"):
        raise ValueError(f"Invalid voice pipeline: '{pipe}'. Expected 'LOCAL' or 'CLOUD'.")

    prov = os.getenv("SAM_VOICE_PROVIDER")
    if prov:
        p_up = prov.strip().upper()
        if p_up == "LOCAL":
            return "LOCAL"
        elif p_up in ("GEMINI", "SARVAM"):
            return "CLOUD"

    if pipe:
        return pipe.strip().upper()

    provider = get_voice_provider()
    return "CLOUD" if provider in ("GEMINI", "SARVAM") else "LOCAL"


def get_llm_provider() -> str:
    """
    Returns authoritative active LLM provider ('OPENROUTER', 'GEMINI', 'XAI', 'OPENAI', or 'LOCAL').
    Completely independent of voice provider selection.
    """
    val = os.getenv("SAM_LLM_PROVIDER")
    if not val:
        val = os.getenv("SAM_LLM_MODE")
    if not val:
        val = os.getenv("SAM_LLM_ENGINE")
    if not val:
        llm_cfg = load_settings().get("llm", {})
        val = llm_cfg.get("provider") or llm_cfg.get("mode") or llm_cfg.get("engine", "CLOUD")

    val_str = str(val or "CLOUD").strip().upper()
    if val_str in ("OPENROUTER", "GEMINI", "XAI", "GROK", "OPENAI", "LOCAL", "LOCAL_1", "LOCAL_2", "CLOUD"):
        return "XAI" if val_str == "GROK" else val_str
    return "OPENROUTER"


def get_llm_mode() -> str:
    """
    Returns the active LLM operational mode policy:
      - 'CLOUD' (default): OpenRouter/Gemini/xAI/etc. Strictly NO local models.
      - 'LOCAL_FIRST': Local Qwen first, cloud fallback.
      - 'CLOUD_FIRST': Cloud providers first, local only as explicit fallback.
    Default remains CLOUD.
    """
    raw = os.getenv("SAM_LLM_MODE")
    if not raw:
        raw = os.getenv("SAM_LLM_PROVIDER")
    if not raw:
        raw = os.getenv("SAM_LLM_ENGINE")
    if not raw:
        llm_cfg = load_settings().get("llm", {})
        raw = llm_cfg.get("mode") or llm_cfg.get("provider") or llm_cfg.get("engine", "CLOUD")

    val_str = str(raw or "CLOUD").strip().upper()
    if val_str in ("CLOUD", "LOCAL_FIRST", "CLOUD_FIRST"):
        return val_str
    if val_str in ("LOCAL", "LOCAL_1", "LOCAL_2", "OFFLINE"):
        return "LOCAL_FIRST"
    return "CLOUD"


def get_llm_engine() -> str:
    """Backward-compatible alias for get_llm_mode."""
    return get_llm_mode()


def get_xai_api_key() -> str:
    """Returns the xAI/Grok API key from environment or settings."""
    return os.getenv("XAI_API_KEY", "").strip().strip("'\"")


def get_xai_model() -> str:
    """Returns the configured xAI/Grok model. Defaults to 'grok-2-latest'."""
    return os.getenv("XAI_MODEL", "").strip().strip("'\"") or "grok-2-latest"


def is_gemini_real_api_allowed() -> bool:
    """Returns True only when real Gemini API requests are explicitly allowed."""
    return os.getenv("GEMINI_REAL_API_ALLOWED", "false").strip().lower() == "true"


def get_gemini_live_model() -> str:
    """
    Returns the Gemini Live model name for the CLOUD voice pipeline.
    Defaults to 'gemini-2.5-flash-native-audio-latest'.
    """
    env_val = os.getenv("GEMINI_LIVE_MODEL")
    if env_val:
        return env_val.strip()
    return load_settings().get("voice", {}).get("gemini_live_model", "gemini-2.5-flash-native-audio-latest")


DEFAULT_OPENROUTER_FREE_MODELS = [
    "openrouter/free",
]


def get_openrouter_free_models_info() -> tuple[list[str], str]:
    """
    Returns (models_list, source_description) resolving configuration precedence:
      1. OPENROUTER_FREE_MODELS env var
      2. settings.json llm.openrouter_free_models or openrouter.free_models
      3. CHAT_MODEL env var (if explicitly set)
      4. Default fallback list (DEFAULT_OPENROUTER_FREE_MODELS)
    """
    env_models = os.getenv("OPENROUTER_FREE_MODELS")
    if env_models:
        parsed = [m.strip().strip("'\"") for m in env_models.split(",") if m.strip()]
        if parsed:
            return parsed, "env:OPENROUTER_FREE_MODELS"

    cfg = load_settings()
    cfg_models = cfg.get("llm", {}).get("openrouter_free_models") or cfg.get("openrouter", {}).get("free_models")
    if isinstance(cfg_models, list) and cfg_models:
        return [str(m).strip() for m in cfg_models if str(m).strip()], "settings.json:llm.openrouter_free_models"

    chat_model = os.getenv("CHAT_MODEL", "").strip().strip("'\"")
    if chat_model:
        models = list(DEFAULT_OPENROUTER_FREE_MODELS)
        if chat_model not in models:
            models.insert(0, chat_model)
        return models[:3], f"env:CHAT_MODEL ({chat_model})"

    return list(DEFAULT_OPENROUTER_FREE_MODELS), "default:DEFAULT_OPENROUTER_FREE_MODELS"


def get_openrouter_free_models() -> list[str]:
    """
    Returns the configurable ordered list of OpenRouter free models for CLOUD LLM mode.
    """
    models, _ = get_openrouter_free_models_info()
    return models


def get_wakeword_mode() -> str:
    """
    Returns the active wake-word operational mode ('FALLBACK', 'CUSTOM', or 'AUTO').
    Semantics:
      - 'FALLBACK': Force VAD + Faster-Whisper exact 'hey sam' fallback.
      - 'CUSTOM': Require custom OpenWakeWord ONNX model and speaker verifier.
      - 'AUTO': Use custom model when both artifacts exist; otherwise safely use fallback.
    Default: 'AUTO'.
    """
    raw = os.getenv("SAM_WAKEWORD_MODE")
    if not raw:
        ww_cfg = load_settings().get("wake_words", {})
        raw = ww_cfg.get("mode", "auto")

    val = str(raw).strip().upper()
    if val not in ("FALLBACK", "CUSTOM", "AUTO"):
        raise ValueError(
            f"Invalid wakeword mode: '{raw}'. Supported values: 'fallback', 'custom', 'auto'."
        )
    return val


def get_wakeword_model_path() -> str:
    """
    Returns the path to the custom OpenWakeWord base model (.onnx).
    Default: 'models/wakeword/hey_sam.onnx'.
    """
    env_path = os.getenv("SAM_WAKEWORD_MODEL_PATH")
    if env_path:
        return env_path.strip()
    ww_cfg = load_settings().get("wake_words", {})
    return ww_cfg.get("model_path", "models/wakeword/hey_sam.onnx")


def get_wakeword_verifier_path() -> str:
    """
    Returns the path to the custom OpenWakeWord speaker verifier model (.pkl).
    Default: 'models/wakeword/hey_sam_speaker.pkl'.
    """
    env_path = os.getenv("SAM_WAKEWORD_VERIFIER_PATH")
    if env_path:
        return env_path.strip()
    ww_cfg = load_settings().get("wake_words", {})
    return ww_cfg.get("verifier_path", "models/wakeword/hey_sam_speaker.pkl")


def get_wakeword_threshold() -> float:
    """
    Returns the activation score threshold for the base wake-word ONNX model.
    Default: 0.38 (calibrated from empirical score distributions: noise <= 0.145, legitimate speech >= 0.391).
    """
    env_val = os.getenv("SAM_WAKEWORD_THRESHOLD")
    if env_val is not None:
        try:
            return float(env_val)
        except ValueError:
            pass
    ww_cfg = load_settings().get("wake_words", {})
    return float(ww_cfg.get("wake_threshold", 0.38))


def get_wakeword_verifier_threshold() -> float:
    """
    Returns the confidence threshold for the speaker verifier model.
    Default: 0.5.
    """
    env_val = os.getenv("SAM_WAKEWORD_VERIFIER_THRESHOLD")
    if env_val is not None:
        try:
            return float(env_val)
        except ValueError:
            pass
    ww_cfg = load_settings().get("wake_words", {})
    return float(ww_cfg.get("verifier_threshold", 0.5))


# ── External Local LLM Endpoint Configuration (local_1, local_2) ───────────
# Sam is strictly an agent, not a model runtime. Connects to external HTTP endpoints.

MODEL_PROFILE_MAP = {
    "A": "SEPARATE_LOCAL",
    "SEPARATE_LOCAL": "SEPARATE_LOCAL",
    "B": "UNIFIED_MULTIMODAL",
    "UNIFIED_MULTIMODAL": "UNIFIED_MULTIMODAL",
    "C": "LOCAL_REASONING_CLOUD_VISION",
    "LOCAL_REASONING_CLOUD_VISION": "LOCAL_REASONING_CLOUD_VISION",
    "D": "CLOUD_ONLY",
    "CLOUD_ONLY": "CLOUD_ONLY",
    "E": "STRICT_OFFLINE",
    "STRICT_OFFLINE": "STRICT_OFFLINE",
    "LEGACY": "LEGACY",
    "AUTO": "LEGACY",
}


def get_explicit_env_model_profile() -> Optional[str]:
    """Returns explicitly configured SAM_MODEL_PROFILE from environment if set and non-LEGACY."""
    raw = (os.getenv("SAM_MODEL_PROFILE") or "").strip().upper()
    if not raw:
        return None
    mapped = MODEL_PROFILE_MAP.get(raw)
    if mapped and mapped != "LEGACY":
        return mapped
    return None


def get_explicit_env_llm_mode() -> Optional[str]:
    """Returns explicitly configured SAM_LLM_MODE/PROVIDER/ENGINE from environment if set."""
    raw = (
        os.getenv("SAM_LLM_MODE")
        or os.getenv("SAM_LLM_PROVIDER")
        or os.getenv("SAM_LLM_ENGINE")
        or ""
    ).strip().upper()
    if not raw:
        return None
    if raw in ("CLOUD", "LOCAL_FIRST", "CLOUD_FIRST"):
        return raw
    if raw in ("LOCAL", "LOCAL_1", "LOCAL_2", "OFFLINE"):
        return "LOCAL_FIRST"
    return "CLOUD"


def get_model_profile() -> str:
    """
    Returns active model routing profile using unambiguous precedence:
      1. Strict offline / hard security lock in settings.json when not explicitly overridden by env profile.
      2. Explicit SAM_MODEL_PROFILE environment variable.
      3. Explicit SAM_LLM_MODE=CLOUD environment variable (overrides settings.json local profiles).
      4. Configured settings.json llm.model_profile.
      5. Repository default ('LEGACY').
    """
    cfg_raw = str(load_settings().get("llm", {}).get("model_profile", "LEGACY") or "LEGACY").strip().upper()
    cfg_profile = MODEL_PROFILE_MAP.get(cfg_raw, "LEGACY")

    env_profile = get_explicit_env_model_profile()
    if env_profile:
        return env_profile

    env_mode = get_explicit_env_llm_mode()
    if env_mode == "CLOUD":
        if cfg_profile == "STRICT_OFFLINE" or not is_cloud_inference_allowed_raw_check():
            return "STRICT_OFFLINE"
        return "CLOUD_ONLY"

    return cfg_profile


def is_cloud_inference_allowed_raw_check() -> bool:
    """Checks explicit cloud-fallback disallow flags without causing profile recursion."""
    raw = os.getenv("SAM_ALLOW_CLOUD_FALLBACK")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    return bool(load_settings().get("llm", {}).get("allow_cloud_fallback", True))


def is_external_local_endpoint_enabled() -> bool:
    """
    True when local reasoning/vision should connect to external HTTP endpoints
    (sam-model-runtime) rather than loading duplicate OpenVINO weights in-process.
    """
    if os.getenv("SAM_LOCAL_INPROCESS_FALLBACK", "").strip().lower() in ("1", "true", "yes"):
        return False
    env_flag = os.getenv("SAM_LOCAL_ENDPOINT_MODE", "").strip().lower()
    if env_flag in ("1", "true", "yes"):
        return True
    if env_flag in ("0", "false", "no"):
        return False
    env_profile_raw = os.getenv("SAM_MODEL_PROFILE", "").strip().upper()
    if env_profile_raw:
        env_profile = MODEL_PROFILE_MAP.get(env_profile_raw, "LEGACY")
        if env_profile in ("SEPARATE_LOCAL", "UNIFIED_MULTIMODAL", "LOCAL_REASONING_CLOUD_VISION", "STRICT_OFFLINE"):
            return True
        if env_profile == "CLOUD_ONLY":
            return False
    cfg_flag = load_settings().get("llm", {}).get("external_endpoint_mode")
    if cfg_flag is not None and bool(cfg_flag):
        return True
    profile = get_model_profile()
    if profile in ("SEPARATE_LOCAL", "UNIFIED_MULTIMODAL", "LOCAL_REASONING_CLOUD_VISION", "STRICT_OFFLINE"):
        return True
    if (
        (os.getenv("SAM_REASONING_BASE_URL") or os.getenv("SAM_VISION_BASE_URL"))
        and get_llm_mode() in ("LOCAL_FIRST", "CLOUD_FIRST")
    ):
        return True
    return False


def is_paid_fallback_enabled() -> bool:
    """Returns True only when paid cloud fallback providers (e.g. OpenAI) are explicitly permitted."""
    raw = os.getenv("SAM_ALLOW_PAID_FALLBACK")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    return bool(load_settings().get("llm", {}).get("paid_fallback_enabled", False))


def is_cloud_inference_allowed() -> bool:
    """Returns False under STRICT_OFFLINE profile or SAM_ALLOW_CLOUD_FALLBACK=false."""
    if get_model_profile() == "STRICT_OFFLINE":
        return False
    raw = os.getenv("SAM_ALLOW_CLOUD_FALLBACK")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    return bool(load_settings().get("llm", {}).get("allow_cloud_fallback", True))


def get_local_inference_timeout() -> float:
    """Returns configured local endpoint request timeout in seconds."""
    raw = os.getenv("SAM_LOCAL_TIMEOUT_SEC") or os.getenv("LOCAL_INFERENCE_TIMEOUT_SEC")
    if raw:
        try:
            return max(1.0, float(raw.strip()))
        except ValueError:
            pass
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_1", {})
    return float(cfg.get("timeout", 30.0))


def get_local_endpoint_1() -> str:
    """Returns external endpoint URL for local_1 (reasoning endpoint)."""
    env_val = (
        os.getenv("SAM_REASONING_BASE_URL")
        or os.getenv("LOCAL_1_ENDPOINT")
        or os.getenv("LOCAL_LLM_ENDPOINT")
    )
    if env_val:
        return env_val.strip().rstrip("/")
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_1", {})
    return cfg.get("endpoint", "http://127.0.0.1:8101/v1").rstrip("/")


def get_local_model_1() -> str:
    """Returns default model name for local_1 (reasoning)."""
    env_val = (
        os.getenv("SAM_REASONING_MODEL")
        or os.getenv("LOCAL_1_MODEL")
        or os.getenv("LOCAL_LLM_MODEL")
    )
    if env_val:
        return env_val.strip()
    if get_model_profile() == "UNIFIED_MULTIMODAL":
        return os.getenv("SAM_UNIFIED_MODEL", "Qwen3-VL-4B-Instruct").strip()
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_1", {})
    return cfg.get("model", "Qwen3-4B-Instruct-2507")


def get_local_endpoint_2() -> str:
    """Returns external endpoint URL for local_2 (vision / unified multimodal endpoint)."""
    if get_model_profile() == "UNIFIED_MULTIMODAL" and not os.getenv("SAM_VISION_BASE_URL"):
        return get_local_endpoint_1()
    env_val = (
        os.getenv("SAM_VISION_BASE_URL")
        or os.getenv("LOCAL_VISION_ENDPOINT")
        or os.getenv("LOCAL_2_ENDPOINT")
    )
    if env_val:
        return env_val.strip().rstrip("/")
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_2", {})
    return cfg.get("endpoint", "http://127.0.0.1:8102/v1").rstrip("/")


def get_local_model_2() -> str:
    """Returns default model name for local_2 (vision / unified multimodal)."""
    if get_model_profile() == "UNIFIED_MULTIMODAL" and not os.getenv("SAM_VISION_MODEL"):
        return get_local_model_1()
    env_val = (
        os.getenv("SAM_VISION_MODEL")
        or os.getenv("LOCAL_2_MODEL")
    )
    if env_val:
        return env_val.strip()
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_2", {})
    return cfg.get("model", "Qwen3-VL-4B-Instruct")


def get_reasoning_provider() -> str:
    """Returns configured primary reasoning provider."""
    env_val = os.getenv("SAM_REASONING_PROVIDER")
    if env_val:
        return env_val.strip().lower()
    prof = get_model_profile()
    if prof in ("SEPARATE_LOCAL", "UNIFIED_MULTIMODAL", "LOCAL_REASONING_CLOUD_VISION", "STRICT_OFFLINE"):
        return "local_1"
    if prof == "CLOUD_ONLY":
        return "openrouter"
    return str(load_settings().get("llm", {}).get("reasoning", {}).get("provider") or get_llm_provider()).strip().lower()


def get_reasoning_base_url() -> str:
    return get_local_endpoint_1()


def get_reasoning_model() -> str:
    return get_local_model_1()


def get_reasoning_fallback_order() -> List[str]:
    env_val = os.getenv("SAM_REASONING_FALLBACK_ORDER")
    if env_val:
        return [p.strip().lower() for p in env_val.split(",") if p.strip()]
    prof = get_model_profile()
    if prof == "STRICT_OFFLINE":
        return ["local_1"]
    if prof == "CLOUD_ONLY":
        order = ["openrouter", "gemini"]
    elif prof in ("SEPARATE_LOCAL", "UNIFIED_MULTIMODAL", "LOCAL_REASONING_CLOUD_VISION"):
        order = ["local_1", "gemini", "openrouter"]
    else:
        order = list(load_settings().get("llm", {}).get("reasoning", {}).get("fallback_order") or [])
    if is_paid_fallback_enabled() and "openai" not in order:
        order.append("openai")
    return order


def get_vision_provider() -> str:
    """Returns configured primary vision provider."""
    env_val = os.getenv("SAM_VISION_PROVIDER")
    if env_val:
        return env_val.strip().lower()
    prof = get_model_profile()
    if prof == "SEPARATE_LOCAL" or prof == "STRICT_OFFLINE":
        return "local_2"
    if prof == "UNIFIED_MULTIMODAL":
        return "local_1"
    if prof in ("LOCAL_REASONING_CLOUD_VISION", "CLOUD_ONLY"):
        return "gemini"
    return str(load_settings().get("llm", {}).get("vision", {}).get("provider") or "gemini").strip().lower()


def get_vision_base_url() -> str:
    return get_local_endpoint_2()


def get_vision_model() -> str:
    return get_local_model_2()


def get_vision_fallback_order() -> List[str]:
    env_val = os.getenv("SAM_VISION_FALLBACK_ORDER")
    if env_val:
        return [p.strip().lower() for p in env_val.split(",") if p.strip()]
    prof = get_model_profile()
    if prof == "STRICT_OFFLINE":
        return ["local_2", "local_1"]
    if prof == "UNIFIED_MULTIMODAL":
        order = ["local_1", "gemini", "openrouter"]
    elif prof == "SEPARATE_LOCAL":
        order = ["local_2", "gemini", "openrouter"]
    elif prof in ("LOCAL_REASONING_CLOUD_VISION", "CLOUD_ONLY"):
        order = ["gemini", "openrouter"]
    else:
        order = list(load_settings().get("llm", {}).get("vision", {}).get("fallback_order") or [])
    if is_paid_fallback_enabled() and "openai" not in order and prof != "STRICT_OFFLINE":
        order.append("openai")
    return order


def get_local_llm_endpoint() -> str:
    """Backward-compatible alias for local_1 endpoint."""
    return get_local_endpoint_1()


def get_local_llm_model() -> str:
    """Backward-compatible alias for local_1 model."""
    return get_local_model_1()


def get_local_llm_api_key() -> Optional[str]:
    """Returns optional API key for external local endpoint."""
    env_val = os.getenv("LOCAL_LLM_API_KEY") or os.getenv("LOCAL_1_API_KEY")
    if env_val:
        return env_val.strip()
    return None


def get_llm_fallback_order() -> List[str]:
    """Returns configured fallback order of providers."""
    order = load_settings().get("llm", {}).get("fallback_order")
    if isinstance(order, list) and order:
        return [str(p).lower().strip() for p in order]
    return ["openrouter", "gemini", "openai", "local_1", "local_2"]


def get_llm_providers_config() -> dict:
    """
    Returns the dictionary of configured LLM providers and their endpoint parameters.
    Exactly 5 canonical external endpoints: openrouter, gemini, openai, local_1, local_2.
    """
    cfg = load_settings().get("llm", {}).get("providers", {})
    return {
        "openrouter": {
            "enabled": True,
            "type": "openai_compatible",
            "endpoint": os.getenv("OPENROUTER_BASE_URL", cfg.get("openrouter", {}).get("endpoint", "https://openrouter.ai/api/v1")),
            "model": cfg.get("openrouter", {}).get("model", "openrouter/free"),
            "timeout": float(cfg.get("openrouter", {}).get("timeout", 30.0)),
        },
        "gemini": {
            "enabled": True,
            "type": "gemini",
            "endpoint": cfg.get("gemini", {}).get("endpoint", "https://generativelanguage.googleapis.com"),
            "model": cfg.get("gemini", {}).get("model", "gemini-2.5-flash"),
            "timeout": float(cfg.get("gemini", {}).get("timeout", 30.0)),
        },
        "openai": {
            "enabled": True,
            "type": "openai_compatible",
            "endpoint": cfg.get("openai", {}).get("endpoint", "https://api.openai.com/v1"),
            "model": cfg.get("openai", {}).get("model", "gpt-4o-mini"),
            "timeout": float(cfg.get("openai", {}).get("timeout", 30.0)),
        },
        "local_1": {
            "enabled": True,
            "type": "openai_compatible",
            "endpoint": get_local_endpoint_1(),
            "model": get_local_model_1(),
            "timeout": float(cfg.get("local_1", {}).get("timeout", 30.0)),
        },
        "local_2": {
            "enabled": True,
            "type": "openai_compatible",
            "endpoint": get_local_endpoint_2(),
            "model": get_local_model_2(),
            "timeout": float(cfg.get("local_2", {}).get("timeout", 30.0)),
        },
        "local": {
            "enabled": True,
            "type": "openai_compatible",
            "endpoint": get_local_endpoint_1(),
            "model": get_local_model_1(),
            "timeout": float(cfg.get("local_1", {}).get("timeout", 30.0)),
        },
    }


def is_proactive_enabled() -> bool:
    """Checks whether proactive engine features are enabled in settings."""
    cfg = load_settings().get("proactive", {})
    return bool(cfg.get("enabled", True))


def is_proactive_startup_inference_allowed() -> bool:
    """
    Checks whether automatic LLM inference is permitted during startup.
    Defaults to False to prevent unprompted LLM calls before user commands.
    """
    cfg = load_settings().get("proactive", {})
    return bool(cfg.get("allow_startup_inference", False))


# ── Local Conversational Model (Phase 2D - Qwen3-4B-Instruct-2507) ──────────

def get_local_conversation_model_name() -> str:
    """Returns canonical model name for the local conversational layer."""
    return os.getenv("LOCAL_CONVERSATION_MODEL", "Qwen3-4B-Instruct-2507")


def get_local_conversation_model_repo() -> str:
    """Returns Hugging Face repo ID for downloading OpenVINO INT4 model artifacts."""
    return os.getenv(
        "LOCAL_CONVERSATION_MODEL_REPO",
        "anubhav200/Qwen3-4B-Instruct-2507-openvino-int4",
    )


def get_local_conversation_model_path() -> str:
    """Returns the local filesystem path where the OpenVINO model is stored."""
    default_path = os.path.join(
        BASE_DIR, "models", "conversation", "qwen3-4b-instruct-2507-int4-ov"
    )
    return os.getenv("LOCAL_CONVERSATION_MODEL_PATH", default_path)


def get_local_conversation_device() -> str:
    """
    Returns the target inference device for the local conversational model.
    Defaults to GPU (Intel Arc) if available, with automatic fallback.
    """
    env_dev = os.getenv("LOCAL_CONVERSATION_DEVICE")
    if env_dev:
        return env_dev.strip().upper()
    hw = detect_stt_hardware()
    if hw.get("has_gpu"):
        return "GPU"
    return "CPU"


# ── Local Continuous Visual Perception (Phase P0-B — Disabled by Default) ─────

def is_continuous_perception_enabled() -> bool:
    """Feature flag gating whether continuous perception may be enabled at all.
    Defaults to False; enabling this flag alone STILL does NOT grant capture consent.
    """
    raw = os.getenv("SAM_ENABLE_CONTINUOUS_PERCEPTION")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("perception", {})
    return bool(cfg.get("enabled", False))


def is_perception_cloud_vision_allowed() -> bool:
    """Strictly False during controlled P0-B; requires BOTH global & perception opt-in."""
    if not is_cloud_inference_allowed():
        return False
    raw = os.getenv("SAM_PERCEPTION_ALLOW_CLOUD_VISION")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("perception", {})
    return bool(cfg.get("allow_cloud_vision", False))


def get_perception_config() -> dict:
    """Return bounded configuration settings for Phase P0-B PerceptionService."""
    cfg = load_settings().get("perception", {})

    def _f(env_k: str, cfg_k: str, default: float, min_v: float = 0.0) -> float:
        raw = os.getenv(env_k)
        val = cfg.get(cfg_k, default) if (raw is None or not raw.strip()) else raw.strip()
        try:
            return max(min_v, float(val))
        except Exception:
            return default

    def _i(env_k: str, cfg_k: str, default: int, min_v: int = 1) -> int:
        raw = os.getenv(env_k)
        val = cfg.get(cfg_k, default) if (raw is None or not raw.strip()) else raw.strip()
        try:
            return max(min_v, int(val))
        except Exception:
            return default

    raw_excl = os.getenv("SAM_PERCEPTION_EXCLUDED_APPS")
    if raw_excl is not None and raw_excl.strip():
        excl_apps = [a.strip().lower() for a in raw_excl.split(",") if a.strip()]
    else:
        excl_apps = [str(a).strip().lower() for a in (cfg.get("excluded_apps") or []) if str(a).strip()]

    return {
        "enabled": is_continuous_perception_enabled(),
        "active_fps": _f("SAM_PERCEPTION_ACTIVE_FPS", "active_fps", 4.0, min_v=0.1),
        "low_activity_fps": _f("SAM_PERCEPTION_LOW_ACTIVITY_FPS", "low_activity_fps", 0.5, min_v=0.05),
        "heartbeat_seconds": _f("SAM_PERCEPTION_HEARTBEAT_SECONDS", "heartbeat_seconds", 2.0, min_v=0.25),
        "max_image_edge": _i("SAM_PERCEPTION_MAX_IMAGE_EDGE", "max_image_edge", 1280, min_v=320),
        "ring_max_frames": _i("SAM_PERCEPTION_RING_MAX_FRAMES", "ring_max_frames", 8, min_v=1),
        "ring_max_bytes": _i("SAM_PERCEPTION_RING_MAX_BYTES", "ring_max_bytes", 36700160, min_v=65536),
        "max_frame_age_sec": _f("SAM_PERCEPTION_MAX_FRAME_AGE_SEC", "max_frame_age_sec", 10.0, min_v=0.5),
        "change_threshold": _f("SAM_PERCEPTION_CHANGE_THRESHOLD", "change_threshold", 1.5, min_v=0.1),
        "jpeg_quality": _i("SAM_PERCEPTION_JPEG_QUALITY", "jpeg_quality", 70, min_v=20),
        "capture_backend": (os.getenv("SAM_PERCEPTION_CAPTURE_BACKEND") or str(cfg.get("capture_backend", "mss"))).strip().lower(),
        "allow_cloud_vision": is_perception_cloud_vision_allowed(),
        "excluded_apps": excl_apps,
    }


# ── Deterministic Input Arbitration & Emergency Stop (Phase P0-C) ───────────

def is_input_arbitration_enabled() -> bool:
    """Feature gate for installing OS low-level input hooks (default disabled in CI/base).
    Notice: SafetyController's trusted emergency-stop latch remains active even when hooks are 0.
    """
    raw = os.getenv("SAM_ENABLE_INPUT_ARBITRATION")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("safety", {})
    return bool(cfg.get("enable_input_arbitration", False))


def is_emergency_stop_hook_enabled() -> bool:
    """Whether double-Escape hook detection is enabled whenever input arbitration is active."""
    raw = os.getenv("SAM_ENABLE_EMERGENCY_STOP_HOOK")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("safety", {})
    return bool(cfg.get("enable_emergency_stop_hook", True))


def get_emergency_stop_double_escape_seconds() -> float:
    """Time window (seconds) in which two distinct Escape key-down events trigger emergency stop."""
    raw = os.getenv("SAM_EMERGENCY_STOP_DOUBLE_ESCAPE_SECONDS")
    val = load_settings().get("safety", {}).get("double_escape_seconds", 1.0) if (raw is None or not raw.strip()) else raw.strip()
    try:
        return max(0.2, min(5.0, float(val)))
    except Exception:
        return 1.0


def is_user_takeover_enabled() -> bool:
    """Whether physical/foreign input yields active foreground GUI execution automatically."""
    raw = os.getenv("SAM_USER_TAKEOVER_ENABLED")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("safety", {})
    return bool(cfg.get("user_takeover_enabled", True))


def require_healthy_input_arbiter_for_native_gui() -> bool:
    """When True, native OS GUI automation requires healthy hooks if hooks are enabled/required."""
    raw = os.getenv("SAM_REQUIRE_HEALTHY_INPUT_ARBITER_FOR_NATIVE_GUI")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("safety", {})
    return bool(cfg.get("require_healthy_input_arbiter_for_native_gui", True))


def get_safety_config() -> dict:
    """Return bounded configuration settings for Phase P0-C SafetyController & InputArbiter."""
    return {
        "enable_input_arbitration": is_input_arbitration_enabled(),
        "enable_emergency_stop_hook": is_emergency_stop_hook_enabled(),
        "double_escape_seconds": get_emergency_stop_double_escape_seconds(),
        "user_takeover_enabled": is_user_takeover_enabled(),
        "require_healthy_input_arbiter_for_native_gui": require_healthy_input_arbiter_for_native_gui(),
    }


def is_playwright_aria_ref_enabled() -> bool:
    """Feature flag gating Playwright 1.60+ native aria_snapshot(mode='ai') + aria-ref= adapter (Phase P1-A).

    Defaults to disabled ('0') to provide immediate rollback to legacy semantic DOM grounding.
    """
    raw = os.getenv("SAM_USE_PLAYWRIGHT_ARIA_REF")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("browser", {})
    return bool(cfg.get("use_playwright_aria_ref", False))


def is_dynamic_ui_state_tracker_enabled() -> bool:
    """Feature flag gating Phase P1-B deterministic dynamic UI state tracking, calendar/autocomplete lifecycles & recovery.

    Defaults to enabled ('1') once P1-B is active; set SAM_DYNAMIC_UI_STATE_TRACKER=0 for instant rollback to P1-A.
    """
    raw = os.getenv("SAM_DYNAMIC_UI_STATE_TRACKER")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("browser", {})
    return bool(cfg.get("dynamic_ui_state_tracker", True))


def is_visual_escalation_enabled() -> bool:
    """Feature flag gating Phase P1-C selective local visual grounding & multimodal browser fallback.

    Defaults to disabled ('0') until owner review/acceptance; disabling restores exact P1-B behavior.
    """
    raw = os.getenv("SAM_VISUAL_ESCALATION_ENABLED")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("browser", {})
    return bool(cfg.get("visual_escalation_enabled", False))


def get_visual_escalation_max_per_action() -> int:
    """Maximum VLM visual grounding attempts allowed per single browser action/step (P1-C)."""
    raw = os.getenv("SAM_VISUAL_ESCALATION_MAX_PER_ACTION")
    if raw is not None and raw.strip() != "":
        try:
            return max(0, min(3, int(raw.strip())))
        except ValueError:
            pass
    cfg = load_settings().get("browser", {})
    return max(0, min(3, int(cfg.get("visual_escalation_max_per_action", 1))))


def get_visual_escalation_max_per_task() -> int:
    """Maximum total VLM visual grounding escalations allowed per browser task (P1-C)."""
    raw = os.getenv("SAM_VISUAL_ESCALATION_MAX_PER_TASK")
    if raw is not None and raw.strip() != "":
        try:
            return max(0, min(10, int(raw.strip())))
        except ValueError:
            pass
    cfg = load_settings().get("browser", {})
    return max(0, min(10, int(cfg.get("visual_escalation_max_per_task", 3))))


def is_visual_scene_observer_enabled() -> bool:
    """Feature flag gating Phase V1 read-only Visual Scene Observer.

    Defaults to disabled ('0'); never grants action dispatch authority on its own.
    """
    raw = os.getenv("SAM_VISUAL_SCENE_OBSERVER_ENABLED")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("browser", {})
    return bool(cfg.get("visual_scene_observer_enabled", False))


def is_visual_scene_shadow_mode() -> bool:
    """Feature flag keeping Visual Scene Observer strictly in read-only shadow mode.

    Defaults to enabled ('1') during Phase V1 pilot.
    """
    raw = os.getenv("SAM_VISUAL_SCENE_SHADOW_MODE")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("browser", {})
    return bool(cfg.get("visual_scene_shadow_mode", True))


def get_browser_execution_mode() -> str:
    """Returns configured browser execution routing mode.

    Supported values: 'structured' (default), 'visual_primary', 'adaptive_hybrid'.
    In Phase V1 pilot, non-structured modes remain design/shadow-only unless
    visual coordinate execution is explicitly authorized in a later phase.
    """
    raw = (os.getenv("SAM_BROWSER_EXECUTION_MODE") or "").strip().lower()
    if raw in ("structured", "visual_primary", "adaptive_hybrid"):
        return raw
    cfg_val = str(load_settings().get("browser", {}).get("execution_mode", "structured")).strip().lower()
    if cfg_val in ("structured", "visual_primary", "adaptive_hybrid"):
        return cfg_val
    return "structured"


def is_adaptive_scene_enforcement_enabled() -> bool:
    """Feature flag gating Phase V1.2 adaptive observation, obstruction checks,
    goal-aware reconciled verification, and trusted human handoff enforcement.

    Defaults to disabled ('0') so existing structured production behavior is unchanged.
    Does NOT enable visual coordinate execution or cloud vision.
    """
    raw = os.getenv("SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes")
    cfg = load_settings().get("browser", {})
    return bool(cfg.get("adaptive_scene_enforcement_enabled", False))











