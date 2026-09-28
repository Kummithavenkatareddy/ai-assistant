"""
STT Provider Abstraction for Sam Voice Runtime.

Provides decoupled LocalSTT and SarvamSTT implementations.
Neither provider opens or acquires the physical microphone.
Both consume audio frames supplied by the application-owned AudioInputRuntime.
"""

from __future__ import annotations

import io
import os
import json
import uuid
import wave
from abc import ABC, abstractmethod
from typing import Optional, Any
import numpy as np

from logs.logger import logger
from config.settings import get_voice_provider


class STTProvider(ABC):
    """Abstract contract for speech-to-text providers."""

    @abstractmethod
    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> str:
        """
        Transcribes 16kHz mono audio into text.
        Must NOT open or acquire the physical microphone.
        """
        pass


class LocalSTT(STTProvider):
    """Local STT using Faster-Whisper."""

    @property
    def provider_name(self) -> str:
        return "Faster-Whisper (Local)"

    def __init__(self):
        self._engine = None

    def _get_engine(self):
        if self._engine is None:
            from providers.stt.faster_whisper import get_stt_engine
            self._engine = get_stt_engine()
        return self._engine

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> str:
        if audio is None or len(audio) == 0:
            return ""
        try:
            # Ensure float32 in range [-1.0, 1.0]
            if audio.dtype in (np.int16, np.int32):
                float_audio = audio.astype(np.float32) / 32768.0
            else:
                float_audio = audio.astype(np.float32)

            from services.audio.audio_utils import normalize_audio
            norm_audio = normalize_audio(float_audio, target_peak=0.9, max_gain=3.0)

            engine = self._get_engine()
            from config.settings import load_settings
            stt_cfg = load_settings().get("stt", {})
            beam_size = stt_cfg.get("beam_size", 3)
            language = stt_cfg.get("language", "en")
            initial_prompt = stt_cfg.get("initial_prompt", "Sam, open Spotify, play songs, Chrome, YouTube, search, Windows, start, pause, stop, WhatsApp, message.")

            res = engine.transcribe(
                norm_audio,
                beam_size=beam_size,
                language=language,
                initial_prompt=initial_prompt,
                condition_on_previous_text=False,
                temperature=0.0,
            )
            if hasattr(res, "is_valid") and not res.is_valid:
                logger.info(f"[LocalSTT] Rejected invalid transcript: status={getattr(res, 'status', 'UNKNOWN')} reason={getattr(res, 'rejection_reason', 'REJECTED')}")
                return ""
            text = res.text.strip() if hasattr(res, "text") else str(res).strip()
            return text
        except Exception as exc:
            logger.error(f"[LocalSTT] Transcription error: {exc}")
            return ""


class SarvamSTT(STTProvider):
    """Sarvam STT Provider consuming application audio frames without mic ownership."""

    @property
    def provider_name(self) -> str:
        return "Sarvam STT"

    def __init__(
        self,
        api_key: Optional[str] = None,
        client: Optional[Any] = None,
        language_code: str = "en-IN",
    ):
        self.api_key = api_key or os.getenv("SARVAM_API_KEY") or os.getenv("SARVAM_SUBSCRIPTION_KEY")
        self.language_code = language_code
        self._client = client
        self._local_fallback = LocalSTT()

    def _get_client(self):
        if self._client is not None:
            return self._client

        if os.getenv("SARVAM_MOCK", "false").lower() == "true" or not self.api_key:
            from providers.voice.sarvam_voice import FakeSarvamClient
            self._client = FakeSarvamClient()
            return self._client

        try:
            from sarvamai import SarvamAI
            self._client = SarvamAI(api_subscription_key=self.api_key)
            return self._client
        except Exception as exc:
            logger.warning(f"[SarvamSTT] Failed to initialize SarvamAI client, using mock: {exc}")
            from providers.voice.sarvam_voice import FakeSarvamClient
            self._client = FakeSarvamClient()
            return self._client

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> str:
        if audio is None or len(audio) == 0:
            return ""

        try:
            # Convert float32 or int16 to 16-bit PCM WAV in-memory
            if audio.dtype in (np.float32, np.float64):
                int16_audio = np.clip(audio * 32768.0, -32768, 32767).astype(np.int16)
            else:
                int16_audio = audio.astype(np.int16)

            wav_buf = io.BytesIO()
            with wave.open(wav_buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(int16_audio.tobytes())
            wav_bytes = wav_buf.getvalue()

            client = self._get_client()
            if hasattr(client, "transcribe"):
                res = client.transcribe(wav_bytes)
                if isinstance(res, dict):
                    return res.get("transcript", "").strip()
                return str(res).strip()
            elif hasattr(client, "speech_to_text"):
                wav_buf.seek(0)
                wav_buf.name = "audio.wav"
                res = client.speech_to_text(file=wav_buf, language_code=self.language_code)
                if isinstance(res, dict):
                    return res.get("transcript", "").strip()
                return getattr(res, "transcript", str(res)).strip()
            else:
                return self._local_fallback.transcribe(audio, sample_rate)
        except Exception as exc:
            logger.warning(f"[SarvamSTT] Error transcribing with Sarvam ({exc}), falling back to LocalSTT.")
            return self._local_fallback.transcribe(audio, sample_rate)


class RemoteEndpointSTT(STTProvider):
    """
    Remote / OpenAI-compatible HTTP STT Provider.
    Sends 16kHz WAV audio to an external HTTP endpoint (e.g. /v1/audio/transcriptions).
    Falls back gracefully to LocalSTT on connection or response errors.
    """

    @property
    def provider_name(self) -> str:
        return "Remote Endpoint STT"

    def __init__(
        self,
        endpoint_url: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
    ):
        from config.settings import load_settings
        stt_cfg = load_settings().get("stt", {})
        self.endpoint_url = endpoint_url or os.getenv("STT_ENDPOINT_URL") or stt_cfg.get("endpoint_url", "http://127.0.0.1:8000/v1/audio/transcriptions")
        self.model = model or os.getenv("STT_REMOTE_MODEL") or stt_cfg.get("remote_model", "whisper-1")
        self.api_key = api_key or os.getenv("STT_API_KEY") or stt_cfg.get("api_key", "")
        self._local_fallback = LocalSTT()

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> str:
        if audio is None or len(audio) == 0:
            return ""

        try:
            import urllib.request
            import urllib.error

            if audio.dtype in (np.float32, np.float64):
                int16_audio = np.clip(audio * 32768.0, -32768, 32767).astype(np.int16)
            else:
                int16_audio = audio.astype(np.int16)

            wav_buf = io.BytesIO()
            with wave.open(wav_buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(int16_audio.tobytes())
            wav_bytes = wav_buf.getvalue()

            boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
            body = bytearray()

            body.extend(f"--{boundary}\r\n".encode("utf-8"))
            body.extend(b'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n')
            body.extend(b"Content-Type: audio/wav\r\n\r\n")
            body.extend(wav_bytes)
            body.extend(b"\r\n")

            body.extend(f"--{boundary}\r\n".encode("utf-8"))
            body.extend(b'Content-Disposition: form-data; name="model"\r\n\r\n')
            body.extend(self.model.encode("utf-8"))
            body.extend(b"\r\n")

            body.extend(f"--{boundary}--\r\n".encode("utf-8"))

            req = urllib.request.Request(self.endpoint_url, data=bytes(body), method="POST")
            req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
            if self.api_key:
                req.add_header("Authorization", f"Bearer {self.api_key}")

            with urllib.request.urlopen(req, timeout=10.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                text = data.get("text", "")
                if text:
                    return text.strip()

        except Exception as exc:
            logger.warning(f"[RemoteEndpointSTT] Error calling {self.endpoint_url}: {exc}. Falling back to LocalSTT.")

        return self._local_fallback.transcribe(audio, sample_rate)


class OpenVINOSTT(STTProvider):
    """Local STT using OpenVINO GenAI Whisper Large-v3 on NPU/GPU/CPU with fallback to LocalSTT."""

    @property
    def provider_name(self) -> str:
        dev = getattr(self._engine, "active_device", self._device or "NPU") if self._engine else (self._device or "NPU")
        return f"OpenVINO Whisper ({dev})"

    def __init__(self, device: Optional[str] = None):
        self._engine = None
        self._device = device
        self._local_fallback = LocalSTT()

    def _get_engine(self):
        if self._engine is None:
            try:
                from providers.stt.openvino_whisper import get_openvino_stt_engine
                self._engine = get_openvino_stt_engine(device=self._device)
            except Exception as exc:
                logger.warning(f"[OpenVINOSTT] Failed to get OpenVINO STT engine: {exc}")
                self._engine = None
        return self._engine

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> str:
        if audio is None or len(audio) == 0:
            return ""
        try:
            # Ensure float32 in range [-1.0, 1.0]
            if audio.dtype in (np.int16, np.int32):
                float_audio = audio.astype(np.float32) / 32768.0
            else:
                float_audio = audio.astype(np.float32)

            from services.audio.audio_utils import normalize_audio
            norm_audio = normalize_audio(float_audio, target_peak=0.9, max_gain=3.0)

            engine = self._get_engine()
            if engine is None:
                logger.info("[OpenVINOSTT] OpenVINO unavailable, using LocalSTT fallback.")
                return self._local_fallback.transcribe(audio, sample_rate)

            from config.settings import load_settings
            stt_cfg = load_settings().get("stt", {}) if isinstance(load_settings(), dict) else {}
            beam_size = stt_cfg.get("beam_size", 1)
            language = stt_cfg.get("language", "en")
            initial_prompt = stt_cfg.get("initial_prompt", "Sam, open Spotify, play songs, Chrome, YouTube, search, Windows, start, pause, stop, WhatsApp, message.")

            res = engine.transcribe(
                norm_audio,
                beam_size=beam_size,
                language=language,
                initial_prompt=initial_prompt,
                condition_on_previous_text=False,
                temperature=0.0,
            )
            if hasattr(res, "is_valid") and not res.is_valid:
                logger.info(f"[OpenVINOSTT] Rejected invalid transcript: status={getattr(res, 'status', 'UNKNOWN')} reason={getattr(res, 'rejection_reason', 'REJECTED')}")
                return ""
            text = res.text.strip() if hasattr(res, "text") else str(res).strip()
            return text
        except Exception as exc:
            logger.error(f"[OpenVINOSTT] Transcription error: {exc}. Falling back to LocalSTT.")
            return self._local_fallback.transcribe(audio, sample_rate)


class STTRouter:
    """Selects and routes to configured STTProvider (OpenVINO, Local, Sarvam, or Remote Endpoint)."""

    _providers: dict[str, STTProvider] = {}

    @classmethod
    def get_provider(cls, provider_name: Optional[str] = None, effective_config: Optional[dict] = None) -> STTProvider:
        if effective_config is None:
            from config.settings import resolve_effective_stt_config
            effective_cfg = resolve_effective_stt_config()
        else:
            effective_cfg = effective_config

        if not provider_name:
            name = effective_cfg.get("provider", "OPENVINO").strip().upper()
        else:
            name = provider_name.strip().upper()

        if name in ("SARVAM", "SARVAM_STT"):
            if "SARVAM" not in cls._providers:
                cls._providers["SARVAM"] = SarvamSTT()
            return cls._providers["SARVAM"]
        elif name in ("REMOTE_ENDPOINT", "REMOTE", "ENDPOINT"):
            if "REMOTE_ENDPOINT" not in cls._providers:
                cls._providers["REMOTE_ENDPOINT"] = RemoteEndpointSTT()
            return cls._providers["REMOTE_ENDPOINT"]
        elif name in ("OPENVINO", "OPENVINO_NPU", "OPENVINO_GPU", "OPENVINO_CPU", "NPU", "INTEL_NPU"):
            dev = effective_cfg.get("device", "NPU")
            if "GPU" in name:
                dev = "GPU"
            elif "CPU" in name:
                dev = "CPU"
            cache_key = f"OPENVINO_{dev}"
            if cache_key not in cls._providers:
                cls._providers[cache_key] = OpenVINOSTT(device=dev)
            return cls._providers[cache_key]
        else:
            if "LOCAL" not in cls._providers:
                cls._providers["LOCAL"] = LocalSTT()
            return cls._providers["LOCAL"]

    @classmethod
    def reset(cls) -> None:
        """Clears cached provider instances."""
        cls._providers.clear()


def initialize_stt_provider(effective_config: Optional[dict] = None) -> STTProvider:
    """
    Initializes ONLY the single resolved STT provider according to effective configuration.
    Does NOT initialize unused fallback models in advance.
    """
    if effective_config is None:
        from config.settings import resolve_effective_stt_config
        effective_config = resolve_effective_stt_config()

    provider_type = effective_config.get("provider", "OPENVINO")
    device = effective_config.get("device", "NPU")
    model = effective_config.get("model", "large-v3")

    logger.info(
        f"[STT_INITIALIZE] provider={provider_type} device={device} model={model} "
        f"cache={effective_config.get('enable_cache', True)}"
    )

    if provider_type == "OPENVINO":
        from providers.stt.openvino_whisper import get_openvino_stt_engine
        engine = get_openvino_stt_engine(
            model_path=effective_config.get("openvino_model_path"),
            device=device,
            language=effective_config.get("language", "en"),
            cache_dir=effective_config.get("openvino_cache_dir"),
            enable_cache=effective_config.get("enable_cache", True),
        )
        engine.start()
        provider = STTRouter.get_provider("OPENVINO_" + device, effective_config=effective_config)
        return provider
    elif provider_type == "FASTER_WHISPER":
        from providers.stt.faster_whisper import get_stt_engine
        engine = get_stt_engine()
        engine.start()
        provider = STTRouter.get_provider("LOCAL", effective_config=effective_config)
        return provider
    elif provider_type == "SARVAM":
        provider = STTRouter.get_provider("SARVAM", effective_config=effective_config)
        return provider
    elif provider_type == "REMOTE_ENDPOINT":
        provider = STTRouter.get_provider("REMOTE_ENDPOINT", effective_config=effective_config)
        return provider
    else:
        provider = STTRouter.get_provider("LOCAL", effective_config=effective_config)
        return provider


def get_active_stt_engine() -> Any:
    """
    Returns the active low-level SpeechToTextEngine (OpenVINOWhisperSTT or FasterWhisperSTT)
    matching the resolved effective runtime configuration.
    """
    from config.settings import resolve_effective_stt_config
    cfg = resolve_effective_stt_config()
    if cfg.get("provider") == "OPENVINO":
        from providers.stt.openvino_whisper import get_openvino_stt_engine
        return get_openvino_stt_engine(
            model_path=cfg.get("openvino_model_path"),
            device=cfg.get("device", "NPU"),
            language=cfg.get("language", "en"),
            cache_dir=cfg.get("openvino_cache_dir"),
            enable_cache=cfg.get("enable_cache", True),
        )
    else:
        from providers.stt.faster_whisper import get_stt_engine
        return get_stt_engine(
            model_size=cfg.get("model", "large-v3"),
            device=cfg.get("device", "cpu"),
            compute_type=cfg.get("compute_type", "int8"),
            language=cfg.get("language", "en"),
        )

