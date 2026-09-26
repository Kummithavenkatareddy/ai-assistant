import os
import json
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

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


def get_stt_provider() -> str:
    """Returns configured STT provider (LOCAL, SARVAM, REMOTE_ENDPOINT)."""
    env_p = os.getenv("STT_PROVIDER")
    if env_p:
        return env_p.strip().upper()
    cfg_p = load_settings().get("stt", {}).get("provider", "LOCAL")
    return str(cfg_p).strip().upper()


def get_stt_model() -> str:
    """Returns configured STT model size/name (e.g. base.en, tiny.en, small.en)."""
    return os.getenv("STT_MODEL_SIZE") or load_settings().get("stt", {}).get("model", "base.en")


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
    Returns authoritative active LLM provider ('OPENROUTER', 'GEMINI', or 'LOCAL').
    Defaults strictly to 'LOCAL'.
    Completely independent of voice provider selection.
    Evaluates:
      1. SAM_LLM_PROVIDER env var
      2. SAM_LLM_MODE env var
      3. SAM_LLM_ENGINE env var
      4. settings.json llm.provider / llm.mode / llm.engine
    """
    val = os.getenv("SAM_LLM_PROVIDER")
    if not val:
        val = os.getenv("SAM_LLM_MODE")
    if not val:
        val = os.getenv("SAM_LLM_ENGINE")
    if not val:
        llm_cfg = load_settings().get("llm", {})
        val = llm_cfg.get("provider") or llm_cfg.get("mode") or llm_cfg.get("engine", "LOCAL")

    val_str = str(val).strip().upper()
    if val_str in ("OPENROUTER", "GEMINI", "OPENAI", "LOCAL", "LOCAL_1", "LOCAL_2"):
        return val_str
    if val_str == "CLOUD":
        return "OPENROUTER"
    return "OPENROUTER"


def get_llm_mode() -> str:
    """Returns 'LOCAL' or 'CLOUD' for backward compatibility."""
    prov = get_llm_provider()
    return "LOCAL" if prov == "LOCAL" else "CLOUD"


def get_llm_engine() -> str:
    """Backward-compatible alias for get_llm_mode."""
    return get_llm_mode()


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
    Default: 0.5.
    """
    env_val = os.getenv("SAM_WAKEWORD_THRESHOLD")
    if env_val is not None:
        try:
            return float(env_val)
        except ValueError:
            pass
    ww_cfg = load_settings().get("wake_words", {})
    return float(ww_cfg.get("wake_threshold", 0.5))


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

def get_local_endpoint_1() -> str:
    """Returns external endpoint URL for local_1 (e.g. vLLM / external inference server)."""
    env_val = os.getenv("LOCAL_1_ENDPOINT") or os.getenv("LOCAL_LLM_ENDPOINT")
    if env_val:
        return env_val.strip().rstrip("/")
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_1", {})
    return cfg.get("endpoint", "http://127.0.0.1:8000/v1").rstrip("/")


def get_local_model_1() -> str:
    """Returns default model name for local_1."""
    env_val = os.getenv("LOCAL_1_MODEL") or os.getenv("LOCAL_LLM_MODEL")
    if env_val:
        return env_val.strip()
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_1", {})
    return cfg.get("model", "local_1_model")


def get_local_endpoint_2() -> str:
    """Returns external endpoint URL for local_2 (e.g. Ollama / LM Studio)."""
    env_val = os.getenv("LOCAL_2_ENDPOINT")
    if env_val:
        return env_val.strip().rstrip("/")
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_2", {})
    return cfg.get("endpoint", "http://127.0.0.1:11434/v1").rstrip("/")


def get_local_model_2() -> str:
    """Returns default model name for local_2."""
    env_val = os.getenv("LOCAL_2_MODEL")
    if env_val:
        return env_val.strip()
    cfg = load_settings().get("llm", {}).get("providers", {}).get("local_2", {})
    return cfg.get("model", "local_2_model")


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








