"""
OpenVINO STT Engine for Sam (Phase NPU Hardware-Acceleration & Persistent Cache).

Runs Whisper Large-v3 natively on Intel NPU (with GPU and CPU fallback) using OpenVINO GenAI.
Supports persistent compiled-model caching to eliminate the cold-start compilation overhead
on subsequent Sam restarts while preserving steady-state (~0.47-0.60s) inference latency.

Preserves:
- Structured TranscriptionResult and TranscriptionStatus
- Strict hallucination / subtitle artifact filtering
- Fine-grained stage metrics (preprocessing, inference, postprocessing, gating, total latency, RTF)
- Single model load residency (loads once at startup, stays resident in memory)
- Exactly-once delivery and turn isolation
- Deterministic cache invalidation and corrupted-cache recovery
"""

import os
import re
import time
import math
import uuid
import json
import hashlib
import shutil
import threading
from typing import Optional, Dict, Any, List, Tuple
import numpy as np

from logs.logger import logger
from config.settings import load_settings, WHISPER_MODEL_SIZE
from providers.stt.faster_whisper import (
    SpeechToTextEngine,
    TranscriptionResult,
    TranscriptionStatus,
    _HALLUCINATION_PATTERNS,
)


def _compute_model_fingerprint(model_dir: str) -> str:
    """Computes a lightweight checksum/fingerprint of the OpenVINO model directory."""
    if not os.path.exists(model_dir):
        return ""
    try:
        # Hash names, sizes, and mtimes of the principal model files
        key_files = sorted([
            f for f in os.listdir(model_dir)
            if f.endswith((".xml", ".bin", ".json")) and not f.startswith(".")
        ])
        h = hashlib.sha256()
        for kf in key_files:
            fp = os.path.join(model_dir, kf)
            stat = os.stat(fp)
            h.update(f"{kf}:{stat.st_size}:{int(stat.st_mtime)}".encode("utf-8"))
        return h.hexdigest()[:16]
    except Exception as exc:
        logger.debug(f"[OpenVINOWhisperSTT] Failed to compute model fingerprint: {exc}")
        return "unknown_fingerprint"


class OpenVINOWhisperSTT(SpeechToTextEngine):
    """
    OpenVINO GenAI STT Engine for Whisper Large-v3.
    Targeted for Intel NPU (AI Boost) with persistent compiled-model caching and fallback to GPU/CPU.
    """

    def __init__(
        self,
        model_path: Optional[str] = None,
        device: str = "NPU",
        fallback_devices: Optional[List[str]] = None,
        language: str = "en",
        cache_dir: Optional[str] = None,
        enable_cache: bool = True,
    ):
        settings = load_settings()
        stt_cfg = settings.get("stt", {}) if isinstance(settings, dict) else {}

        project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        default_model_dir = os.path.join(project_root, "models", "stt", "openvino-whisper-large-v3-int8")
        
        self.model_path = model_path or stt_cfg.get("openvino_model_path", default_model_dir)
        self.requested_device = (device or stt_cfg.get("device", "NPU")).strip().upper()
        self.active_device = self.requested_device
        
        # Base cache directory (e.g. models/cache/openvino)
        configured_cache_root = cache_dir or stt_cfg.get("openvino_cache_dir", os.path.join(project_root, "models", "cache", "openvino"))
        self.cache_root = os.path.abspath(configured_cache_root)
        self.enable_cache = enable_cache if enable_cache is not None else stt_cfg.get("enable_cache", True)
        
        # Fallback chain: e.g. ["NPU", "GPU", "CPU"]
        if fallback_devices is not None:
            self.fallback_devices = fallback_devices
        else:
            configured_fallbacks = stt_cfg.get("fallback_devices", ["GPU", "CPU"])
            self.fallback_devices = [d.strip().upper() for d in configured_fallbacks if d.strip().upper() != self.requested_device]

        self.language = language or stt_cfg.get("language", "en")
        self.beam_size = int(stt_cfg.get("beam_size", 3))
        self.no_speech_threshold = float(stt_cfg.get("no_speech_threshold", 0.6))
        self.log_prob_threshold = float(stt_cfg.get("log_prob_threshold", -1.0))
        self.compression_ratio_threshold = float(stt_cfg.get("compression_ratio_threshold", 2.4))
        self.initial_prompt = stt_cfg.get(
            "initial_prompt",
            "Sam, open Spotify, play songs, Chrome, YouTube, search, Windows, start, pause, stop, WhatsApp, message."
        )

        self._pipeline = None
        self._model_lock = threading.Lock()
        self._is_loaded = False
        self.last_metrics: Dict[str, Any] = {}
        self.load_duration_sec: float = 0.0
        self.last_cache_status: str = "DISABLED"
        self.active_cache_path: Optional[str] = None

    @property
    def is_loaded(self) -> bool:
        return self._is_loaded

    def get_device_cache_dir(self, dev: str) -> str:
        """Returns the device-specific cache directory for Whisper Large-v3."""
        model_name = os.path.basename(os.path.normpath(self.model_path)) or "whisper-large-v3-int8"
        return os.path.join(self.cache_root, dev.lower(), model_name)

    def _get_openvino_versions(self) -> Tuple[str, str]:
        """Inspects installed OpenVINO and OpenVINO GenAI version strings."""
        ov_ver = "unknown"
        genai_ver = "unknown"
        try:
            import openvino as ov
            ov_ver = getattr(ov, "__version__", "unknown")
        except Exception:
            pass
        try:
            import openvino_genai as ov_genai
            genai_ver = getattr(ov_genai, "__version__", "unknown")
        except Exception:
            pass
        return ov_ver, genai_ver

    def _is_cache_valid(self, dev_cache_dir: str, dev: str) -> bool:
        """
        Validates whether the existing cache directory contains valid, compatible compiled artifacts.
        Logs an explicit reason on EVERY miss/invalidation branch.
        Returns True if cache HIT is expected, False if MISS or invalid.
        """
        if not os.path.exists(dev_cache_dir):
            logger.info(f"[OPENVINO_CACHE] validation=MISS reason=dir_missing path='{dev_cache_dir}'")
            return False

        # Must have compiled cache files (.blob, .cl_cache, etc.)
        cache_files = [f for f in os.listdir(dev_cache_dir) if not f.startswith("cache_manifest")]
        if not cache_files:
            logger.info(f"[OPENVINO_CACHE] validation=MISS reason=no_compiled_blobs path='{dev_cache_dir}'")
            return False

        manifest_path = os.path.join(dev_cache_dir, "cache_manifest.json")
        if not os.path.exists(manifest_path):
            logger.info(
                f"[OPENVINO_CACHE] validation=MISS reason=manifest_missing blobs={len(cache_files)} path='{dev_cache_dir}'"
            )
            return False

        try:
            with open(manifest_path, "r", encoding="utf-8") as mf:
                manifest = json.load(mf)

            ov_ver, genai_ver = self._get_openvino_versions()
            current_fingerprint = _compute_model_fingerprint(self.model_path)

            if manifest.get("device") != dev:
                logger.info(f"[OPENVINO_CACHE] validation=MISS reason=device_mismatch ({manifest.get('device')} != {dev})")
                return False
            if manifest.get("openvino_version") != ov_ver:
                logger.info(f"[OPENVINO_CACHE] Invalidation: OpenVINO version changed ({manifest.get('openvino_version')} -> {ov_ver})")
                return False
            if manifest.get("openvino_genai_version") != genai_ver:
                logger.info(f"[OPENVINO_CACHE] Invalidation: GenAI version changed ({manifest.get('openvino_genai_version')} -> {genai_ver})")
                return False
            if manifest.get("model_fingerprint") != current_fingerprint:
                logger.info(
                    f"[OPENVINO_CACHE] Invalidation: Model files modified or fingerprint mismatch "
                    f"({manifest.get('model_fingerprint')} != {current_fingerprint})."
                )
                return False

            return True
        except Exception as exc:
            logger.warning(f"[OpenVINOWhisperSTT] Failed to read/validate cache manifest: {exc}")
            return False

    def _write_cache_manifest(self, dev_cache_dir: str, dev: str) -> None:
        """Writes the compatibility manifest after a successful model compilation."""
        try:
            os.makedirs(dev_cache_dir, exist_ok=True)
            ov_ver, genai_ver = self._get_openvino_versions()
            current_fingerprint = _compute_model_fingerprint(self.model_path)
            manifest_data = {
                "device": dev,
                "model_path": self.model_path,
                "model_fingerprint": current_fingerprint,
                "openvino_version": ov_ver,
                "openvino_genai_version": genai_ver,
                "created_at": time.time(),
                "status": "VALID",
            }
            manifest_path = os.path.join(dev_cache_dir, "cache_manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as mf:
                json.dump(manifest_data, mf, indent=2)
            logger.debug(f"[OpenVINOWhisperSTT] Wrote cache manifest to '{manifest_path}'.")
        except Exception as exc:
            logger.warning(f"[OpenVINOWhisperSTT] Could not write cache manifest: {exc}")

    def _clean_cache_dir(self, dev_cache_dir: str) -> None:
        """Safely clears corrupted or invalidated cache directory contents (handling Windows read-only blobs)."""
        if not os.path.exists(dev_cache_dir):
            return
        import stat

        def _handle_readonly(func: Any, path: str, exc_info: Any) -> None:
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
                func(path)
            except Exception as inner_exc:
                logger.debug(f"[OpenVINOWhisperSTT] Could not remove read-only item '{path}': {inner_exc}")

        errors: list[str] = []
        for item in os.listdir(dev_cache_dir):
            item_path = os.path.join(dev_cache_dir, item)
            try:
                if os.path.isfile(item_path) or os.path.islink(item_path):
                    try:
                        os.chmod(item_path, stat.S_IWRITE | stat.S_IREAD)
                    except OSError:
                        pass
                    os.unlink(item_path)
                elif os.path.isdir(item_path):
                    shutil.rmtree(item_path, onerror=_handle_readonly)
            except Exception as item_exc:
                errors.append(f"{item}: {item_exc}")
        if errors:
            logger.warning(f"[OpenVINOWhisperSTT] Partial cache clean in '{dev_cache_dir}': {'; '.join(errors[:4])}")
        else:
            logger.info(f"[OPENVINO_CACHE] Cleared cache directory '{dev_cache_dir}'.")

    def _try_load_pipeline_on_device(self, dev: str) -> bool:
        """Attempts to load OpenVINO GenAI WhisperPipeline on a specific target device with persistent caching."""
        try:
            import openvino_genai as ov_genai
            if not os.path.exists(self.model_path):
                logger.error(f"[OpenVINOWhisperSTT] Model path '{self.model_path}' does not exist.")
                return False

            dev_cache_dir = self.get_device_cache_dir(dev) if self.enable_cache else None
            is_cache_hit = False
            needs_manifest_refresh = False

            if self.enable_cache and dev_cache_dir:
                os.makedirs(dev_cache_dir, exist_ok=True)
                manifest_path = os.path.join(dev_cache_dir, "cache_manifest.json")
                ov_ver, genai_ver = self._get_openvino_versions()
                version_isolated = False
                if os.path.exists(manifest_path):
                    try:
                        with open(manifest_path, "r", encoding="utf-8") as mf:
                            existing_manifest = json.load(mf)
                        m_ov = existing_manifest.get("openvino_version")
                        m_ga = existing_manifest.get("openvino_genai_version")
                        if (m_ov and m_ov != ov_ver) or (m_ga and m_ga != genai_ver):
                            safe_ov = re.sub(r"[^0-9A-Za-z_]+", "_", str(ov_ver).split("-")[0]).strip("_") or "alt"
                            alt_cache_dir = f"{dev_cache_dir}__ov{safe_ov}"
                            logger.warning(
                                f"[OPENVINO_CACHE] Preserving existing cache '{dev_cache_dir}' "
                                f"(ov={m_ov}, genai={m_ga}); isolating current runtime "
                                f"(ov={ov_ver}, genai={genai_ver}) to '{alt_cache_dir}'."
                            )
                            dev_cache_dir = alt_cache_dir
                            os.makedirs(dev_cache_dir, exist_ok=True)
                            version_isolated = True
                    except Exception as man_exc:
                        logger.debug(f"[OpenVINOWhisperSTT] Could not inspect manifest for version isolation: {man_exc}")

                is_cache_hit = self._is_cache_valid(dev_cache_dir, dev)
                existing_blobs = [
                    f for f in os.listdir(dev_cache_dir)
                    if not f.startswith("cache_manifest") and f.endswith((".blob", ".cl_cache"))
                ]
                if not is_cache_hit and existing_blobs and not version_isolated:
                    # Preserve persistent compiled blobs! Attempt load directly and refresh manifest on success;
                    # only purge inside explicit corrupted-cache recovery if OpenVINO itself rejects the blob.
                    logger.warning(
                        f"[OPENVINO_CACHE] Manifest missing/stale but {len(existing_blobs)} compiled blob(s) exist in "
                        f"'{dev_cache_dir}'. Preserving cache and attempting direct load before any purge."
                    )
                    is_cache_hit = True  # Attempt reuse with corrupted-cache fallback below
                    needs_manifest_refresh = True

            logger.info(
                f"[OPENVINO_STT_INIT] provider=OPENVINO device={dev} model=large-v3 "
                f"cache={'ENABLED' if self.enable_cache else 'DISABLED'} expected_status={'HIT' if is_cache_hit else 'MISS'}"
            )
            
            t0 = time.time()
            try:
                if self.enable_cache and dev_cache_dir:
                    self._pipeline = ov_genai.WhisperPipeline(self.model_path, device=dev, CACHE_DIR=dev_cache_dir)
                else:
                    self._pipeline = ov_genai.WhisperPipeline(self.model_path, device=dev)
            except Exception as load_exc:
                if is_cache_hit and dev_cache_dir:
                    # Corrupted cache recovery: purge cache and retry cold compile once
                    logger.warning(
                        f"[OPENVINO_CACHE] Corrupted/incompatible cache encountered on '{dev}' ({load_exc}). "
                        f"Purging cache and retrying cold compilation..."
                    )
                    self._clean_cache_dir(dev_cache_dir)
                    os.makedirs(dev_cache_dir, exist_ok=True)
                    is_cache_hit = False
                    t0 = time.time()
                    self._pipeline = ov_genai.WhisperPipeline(self.model_path, device=dev, CACHE_DIR=dev_cache_dir)
                else:
                    raise load_exc

            self.load_duration_sec = time.time() - t0
            self.active_device = dev
            self.active_cache_path = dev_cache_dir
            self._is_loaded = True

            if self.enable_cache and dev_cache_dir:
                if is_cache_hit:
                    self.last_cache_status = "HIT"
                    if needs_manifest_refresh:
                        self._write_cache_manifest(dev_cache_dir, dev)
                    logger.info(
                        f"[OPENVINO_CACHE] status=HIT device={dev} model=large-v3 "
                        f"path={dev_cache_dir} cache_load_sec={self.load_duration_sec:.2f}"
                    )
                else:
                    self.last_cache_status = "MISS"
                    self._write_cache_manifest(dev_cache_dir, dev)
                    logger.info(
                        f"[OPENVINO_CACHE] status=MISS device={dev} model=large-v3 "
                        f"path={dev_cache_dir} compile_sec={self.load_duration_sec:.2f}"
                    )
            else:
                self.last_cache_status = "DISABLED"

            logger.info(
                f"[OPENVINO_STT_READY] device={self.active_device} model=large-v3 "
                f"load_sec={self.load_duration_sec:.2f} resident=True"
            )
            logger.info(
                f"[STT_PROVIDER] provider=OPENVINO device={self.active_device} model=large-v3 "
                f"loaded_once=True load_time={self.load_duration_sec:.2f}s cache_status={self.last_cache_status}"
            )
            return True

        except Exception as exc:
            logger.warning(f"[OpenVINOWhisperSTT] Failed to initialize on device '{dev}': {exc}")
            self._pipeline = None
            self._is_loaded = False
            return False

    def _load_model(self) -> bool:
        if self._is_loaded and self._pipeline is not None:
            return True

        with self._model_lock:
            if self._pipeline is None:
                logger.info("[STT] INITIALIZING (OpenVINO)")
                # 1. Try requested primary device (e.g. NPU)
                if self._try_load_pipeline_on_device(self.requested_device):
                    logger.info(f"[STT] READY (OpenVINO: {self.active_device})")
                    return True

                # 2. Try fallback devices (e.g. GPU, CPU)
                for fb_dev in self.fallback_devices:
                    logger.info(f"[OpenVINOWhisperSTT] Falling back to alternative device: '{fb_dev}'...")
                    if self._try_load_pipeline_on_device(fb_dev):
                        logger.info(f"[STT] READY (OpenVINO Fallback: {fb_dev})")
                        return True

                logger.error("[OpenVINOWhisperSTT] All OpenVINO device targets failed to load.")
                self._is_loaded = False
                return False

        return self._is_loaded

    def start(self) -> bool:
        return self._load_model()

    def stop(self) -> None:
        with self._model_lock:
            self._pipeline = None
            self._is_loaded = False
            logger.info("[OpenVINOWhisperSTT] Stopped and unloaded.")

    def _check_hallucination(
        self,
        text: str,
        avg_logprob: float,
        no_speech_prob: float,
        audio_dur: float,
        compression_ratio: float,
    ) -> Optional[str]:
        """
        Inspects decoded text for common hallucination patterns, subtitle artifacts, and repetition loops.
        Returns a rejection reason if hallucinated, or None if valid.
        """
        clean = text.strip()
        if not clean:
            return "EMPTY_TEXT"
        if not any(ch.isalnum() for ch in clean):
            return "NO_ALPHANUMERIC_SPEECH"

        # Check compression ratio (repetitive loops like 'play play play play')
        if compression_ratio > self.compression_ratio_threshold:
            return f"HIGH_COMPRESSION_RATIO_{compression_ratio:.2f}"

        # Check for immediate word repetition loops (e.g. 'the the the the')
        words = clean.split()
        if len(words) >= 4:
            unique_ratio = len(set(w.lower() for w in words)) / len(words)
            if unique_ratio < 0.35:
                return "WORD_REPETITION_LOOP"

        clean_lower = clean.lower().rstrip(".!?")

        # Check known hallucination patterns on low-energy, short audio, or borderline speech probability
        for pattern in _HALLUCINATION_PATTERNS:
            if pattern.search(clean) or pattern.search(clean_lower):
                return f"SUBTITLE_HALLUCINATION_PATTERN_{clean[:20]}"

        # Short greetings are valid on clear speech; reject only on low-energy/short/borderline audio
        if clean_lower in ("hello", "hi", "hey", "bye", "goodbye", "see you") and (
            no_speech_prob > 0.40 or audio_dur < 0.6
        ):
            return f"SHORT_GREETING_LOW_CONFIDENCE_{clean_lower}"

        # Single word transcripts on short audio with borderline speech probability
        if len(words) == 1 and audio_dur < 1.0 and no_speech_prob > 0.40:
            if clean_lower in ("you", "bye", "hey", "the", "a", "so", "thanks", "thank", "watching"):
                return f"SHORT_AUDIO_SINGLE_WORD_PHANTOM_{clean_lower}"

        return None

    def transcribe(
        self,
        audio_data: np.ndarray,
        cancellation_token: Optional[threading.Event] = None,
        beam_size: int = 1,
        language: Optional[str] = None,
        initial_prompt: Optional[str] = None,
        condition_on_previous_text: bool = False,
        temperature: float = 0.0,
    ) -> TranscriptionResult:
        """
        Transcribes audio samples (16kHz mono float32) using OpenVINO Whisper Large-v3.
        """
        req_id = uuid.uuid4().hex[:8]
        t_start = time.time()

        # 1. Validation & Preprocessing Stage
        t_prep_0 = time.time()
        if audio_data is None or len(audio_data) == 0:
            logger.info("[STT] VALIDATION_SKIPPED reason=EMPTY_AUDIO")
            self.last_metrics = {
                "req_id": req_id,
                "provider": "OPENVINO",
                "device": self.active_device,
                "speech_prob": 0.0,
                "avg_logprob": None,
                "score_source": "NONE",
                "audio_duration_sec": 0.0,
                "preprocessing_sec": 0.0,
                "inference_sec": 0.0,
                "postprocessing_sec": 0.0,
                "gating_sec": 0.0,
                "total_latency_sec": 0.0,
                "rtf": 0.0,
                "decision": "REJECT",
                "reason": "EMPTY_AUDIO",
            }
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.NO_SPEECH,
                rejection_reason="EMPTY_AUDIO",
                duration_sec=0.0,
                latency_sec=0.0,
            )

        # Ensure float32 in [-1.0, 1.0]
        if audio_data.dtype in (np.int16, np.int32):
            float_audio = audio_data.astype(np.float32) / 32768.0
        else:
            float_audio = audio_data.astype(np.float32)

        if float_audio.ndim > 1:
            float_audio = float_audio.mean(axis=-1)

        audio_dur = len(float_audio) / 16000.0

        # Quick energy / silence gate
        rms = float(np.sqrt(np.mean(float_audio ** 2)))
        prep_dur = time.time() - t_prep_0

        if rms < 0.002:  # Pure digital silence / zero noise
            total_lat = time.time() - t_start
            rtf = total_lat / audio_dur if audio_dur > 0 else 0.0
            reason = f"SILENCE_RMS_{rms:.5f}"
            logger.info(
                f"[STT_STAGE_METRICS] req_id={req_id} provider=OPENVINO device={self.active_device} speech_prob=0.00 "
                f"avg_logprob=N/A score_source=ESTIMATED_ACOUSTIC audio_sec={audio_dur:.2f} prep_sec={prep_dur:.4f} infer_sec=0.0000 "
                f"post_sec=0.0000 gate_sec=0.0000 total_sec={total_lat:.4f} rtf={rtf:.2f} "
                f"decision=REJECT reason={reason}"
            )
            self.last_metrics = {
                "req_id": req_id,
                "provider": "OPENVINO",
                "device": self.active_device,
                "speech_prob": 0.0,
                "avg_logprob": None,
                "score_source": "ESTIMATED_ACOUSTIC",
                "audio_duration_sec": audio_dur,
                "preprocessing_sec": prep_dur,
                "inference_sec": 0.0,
                "postprocessing_sec": 0.0,
                "gating_sec": 0.0,
                "total_latency_sec": total_lat,
                "rtf": rtf,
                "decision": "REJECT",
                "reason": reason,
            }
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.NO_SPEECH,
                rejection_reason=reason,
                speech_prob=0.0,
                avg_logprob=-9.9,
                no_speech_prob=1.0,
                duration_sec=audio_dur,
                latency_sec=total_lat,
            )

        # 2. Ensure Model is Loaded
        if not self._is_loaded:
            if not self._load_model():
                logger.error(f"[OpenVINOWhisperSTT] Engine not initialized; transcription aborted (req_id={req_id}).")
                self.last_metrics = {
                    "req_id": req_id,
                    "provider": "OPENVINO",
                    "device": self.active_device,
                    "speech_prob": 0.0,
                    "avg_logprob": None,
                    "score_source": "NONE",
                    "audio_duration_sec": audio_dur,
                    "preprocessing_sec": prep_dur,
                    "inference_sec": 0.0,
                    "postprocessing_sec": 0.0,
                    "gating_sec": 0.0,
                    "total_latency_sec": time.time() - t_start,
                    "rtf": 0.0,
                    "decision": "REJECT",
                    "reason": "MODEL_NOT_INITIALIZED",
                }
                return TranscriptionResult(
                    text="",
                    confidence="LOW",
                    status=TranscriptionStatus.NO_SPEECH,
                    rejection_reason="MODEL_NOT_INITIALIZED",
                    duration_sec=audio_dur,
                    latency_sec=time.time() - t_start,
                )

        if cancellation_token and cancellation_token.is_set():
            logger.info(f"[STT] CANCELLED req_id={req_id}")
            self.last_metrics = {
                "req_id": req_id,
                "provider": "OPENVINO",
                "device": self.active_device,
                "speech_prob": 0.0,
                "avg_logprob": None,
                "score_source": "NONE",
                "audio_duration_sec": audio_dur,
                "preprocessing_sec": prep_dur,
                "inference_sec": 0.0,
                "postprocessing_sec": 0.0,
                "gating_sec": 0.0,
                "total_latency_sec": time.time() - t_start,
                "rtf": 0.0,
                "decision": "REJECT",
                "reason": "CANCELLED",
            }
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.NO_SPEECH,
                rejection_reason="CANCELLED",
                duration_sec=audio_dur,
                latency_sec=time.time() - t_start,
            )

        # 3. Model Inference Stage
        t_infer_0 = time.time()
        try:
            # Build generation config
            gen_config = self._pipeline.get_generation_config()
            target_lang = language or self.language
            gen_config.language = f"<|{target_lang}|>" if not target_lang.startswith("<|") else target_lang
            gen_config.task = "transcribe"
            gen_config.return_timestamps = True
            gen_config.max_new_tokens = 128

            # Preserve NPU prompt constraint: omit initial_prompt on NPU to prevent static ROI overflow
            init_prompt = initial_prompt or self.initial_prompt
            if init_prompt and self.active_device != "NPU":
                gen_config.initial_prompt = init_prompt

            # Convert numpy array to list of floats for OpenVINO GenAI WhisperPipeline
            audio_list = float_audio.tolist()

            with self._model_lock:
                raw_res = self._pipeline.generate(audio_list, gen_config)

            infer_dur = time.time() - t_infer_0

        except Exception as exc:
            infer_dur = time.time() - t_infer_0
            logger.error(f"[OpenVINOWhisperSTT] Inference error (req_id={req_id}): {exc}", exc_info=True)
            err_reason = f"INFERENCE_ERROR: {exc}"
            self.last_metrics = {
                "req_id": req_id,
                "provider": "OPENVINO",
                "device": self.active_device,
                "speech_prob": 0.0,
                "avg_logprob": None,
                "score_source": "NONE",
                "audio_duration_sec": audio_dur,
                "preprocessing_sec": prep_dur,
                "inference_sec": infer_dur,
                "postprocessing_sec": 0.0,
                "gating_sec": 0.0,
                "total_latency_sec": time.time() - t_start,
                "rtf": 0.0,
                "decision": "REJECT",
                "reason": err_reason,
            }
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.NO_SPEECH,
                rejection_reason=err_reason,
                duration_sec=audio_dur,
                latency_sec=time.time() - t_start,
            )

        # 4. Post-processing Stage
        t_post_0 = time.time()
        decoded_text = ""
        if hasattr(raw_res, "texts") and raw_res.texts:
            decoded_text = raw_res.texts[0].strip()
        elif hasattr(raw_res, "chunks") and raw_res.chunks:
            decoded_text = " ".join(c.text for c in raw_res.chunks).strip()

        # Score parsing and explicit measurement provenance (true logprobs <= 0.0 vs OpenVINO placeholder scores > 0.0)
        raw_scores = getattr(raw_res, "scores", None) or []
        numeric_scores: List[float] = []
        for sc in raw_scores:
            try:
                fsc = float(sc)
                if math.isfinite(fsc):
                    numeric_scores.append(fsc)
            except Exception:
                pass
        has_valid_model_logprob = bool(numeric_scores) and all(sc <= 0.0 for sc in numeric_scores)
        avg_logprob: Optional[float] = (
            float(sum(numeric_scores) / len(numeric_scores)) if has_valid_model_logprob else None
        )
        score_source = "MODEL_LOGPROB" if has_valid_model_logprob else "ESTIMATED_ACOUSTIC"

        # Estimate compression ratio for repetition check
        compression_ratio = 1.0
        if decoded_text:
            text_bytes = decoded_text.encode("utf-8")
            import zlib
            compressed = zlib.compress(text_bytes)
            compression_ratio = len(text_bytes) / max(len(compressed), 1)

        # Derive speech_prob from measured model logprob if valid, else explicit RMS acoustic estimate
        if not decoded_text:
            speech_prob = 0.0
            no_speech_prob = 1.0
        elif has_valid_model_logprob and avg_logprob is not None:
            speech_prob = max(0.05, min(0.99, math.exp(max(-4.0, avg_logprob))))
            no_speech_prob = 1.0 - speech_prob
        elif rms > 0.015:
            speech_prob = 0.95
            no_speech_prob = 0.05
        else:
            speech_prob = max(0.40, min(0.90, rms * 40.0))
            no_speech_prob = 1.0 - speech_prob

        post_dur = time.time() - t_post_0

        # 5. Quality Gating & Validation Stage
        t_gate_0 = time.time()

        if not decoded_text:
            status = TranscriptionStatus.NO_SPEECH
            rejection_reason = "NO_SPEECH_DECODED"
            confidence = "LOW"
        else:
            # Hallucination check
            hallucination_reason = self._check_hallucination(
                decoded_text,
                avg_logprob if avg_logprob is not None else 0.0,
                no_speech_prob,
                audio_dur,
                compression_ratio,
            )
            if hallucination_reason:
                status = TranscriptionStatus.HALLUCINATION_FILTERED
                rejection_reason = hallucination_reason
                confidence = "LOW"
            elif speech_prob < (1.0 - self.no_speech_threshold) or (
                avg_logprob is not None and avg_logprob < self.log_prob_threshold and avg_logprob != 0.0
            ):
                status = TranscriptionStatus.LOW_CONFIDENCE
                rejection_reason = f"LOW_CONFIDENCE_SPEECH_PROB_{speech_prob:.2f}"
                confidence = "LOW"
            else:
                status = TranscriptionStatus.VALID_TRANSCRIPT
                rejection_reason = None
                confidence = "HIGH" if speech_prob >= 0.80 else "MEDIUM"

        gate_dur = time.time() - t_gate_0
        total_lat = time.time() - t_start
        rtf = total_lat / audio_dur if audio_dur > 0 else 0.0

        decision = "ACCEPT" if status == TranscriptionStatus.VALID_TRANSCRIPT else "REJECT"
        avg_logprob_str = f"{avg_logprob:.2f}" if avg_logprob is not None else "N/A"

        # Structured stage observability log
        logger.info(
            f"[STT_STAGE_METRICS] req_id={req_id} provider=OPENVINO device={self.active_device} speech_prob={speech_prob:.2f} "
            f"avg_logprob={avg_logprob_str} score_source={score_source} audio_sec={audio_dur:.2f} prep_sec={prep_dur:.4f} infer_sec={infer_dur:.4f} "
            f"post_sec={post_dur:.4f} gate_sec={gate_dur:.4f} total_sec={total_lat:.4f} rtf={rtf:.2f} "
            f"decision={decision} reason={rejection_reason or 'VALID'}"
        )

        self.last_metrics = {
            "req_id": req_id,
            "provider": "OPENVINO",
            "device": self.active_device,
            "speech_prob": speech_prob,
            "avg_logprob": avg_logprob,
            "score_source": score_source,
            "audio_duration_sec": audio_dur,
            "preprocessing_sec": prep_dur,
            "inference_sec": infer_dur,
            "postprocessing_sec": post_dur,
            "gating_sec": gate_dur,
            "total_latency_sec": total_lat,
            "rtf": rtf,
            "decision": decision,
            "reason": rejection_reason or "VALID",
        }

        # Build segments list if available
        segments = []
        if hasattr(raw_res, "chunks") and raw_res.chunks:
            for ch in raw_res.chunks:
                segments.append({
                    "start": float(ch.start_ts),
                    "end": float(ch.end_ts),
                    "text": ch.text,
                })

        return TranscriptionResult(
            text=decoded_text if status == TranscriptionStatus.VALID_TRANSCRIPT else "",
            confidence=confidence,
            status=status,
            rejection_reason=rejection_reason,
            speech_prob=speech_prob,
            avg_logprob=avg_logprob if avg_logprob is not None else 0.0,
            no_speech_prob=no_speech_prob,
            compression_ratio=compression_ratio,
            duration_sec=audio_dur,
            latency_sec=total_lat,
            language=target_lang,
            segments=segments,
        )

    def health_check(self) -> Dict[str, Any]:
        return {
            "status": "HEALTHY" if self._is_loaded else "STANDBY",
            "provider": "OPENVINO",
            "requested_device": self.requested_device,
            "active_device": self.active_device,
            "model_path": self.model_path,
            "cache_root": self.cache_root,
            "active_cache_path": self.active_cache_path,
            "cache_status": self.last_cache_status,
            "is_loaded": self._is_loaded,
            "load_duration_sec": self.load_duration_sec,
            "last_metrics": self.last_metrics,
        }


# Singleton instance for single model load and residency
_openvino_stt_instance: Optional[OpenVINOWhisperSTT] = None
_openvino_stt_lock = threading.Lock()


def get_openvino_stt_engine(
    model_path: Optional[str] = None,
    device: Optional[str] = None,
    language: Optional[str] = None,
    cache_dir: Optional[str] = None,
    enable_cache: Optional[bool] = None,
) -> OpenVINOWhisperSTT:
    """
    Returns the persistent singleton OpenVINO Whisper STT engine.
    Loads once and remains resident across Sam execution.
    """
    global _openvino_stt_instance
    if _openvino_stt_instance is None:
        with _openvino_stt_lock:
            if _openvino_stt_instance is None:
                settings = load_settings()
                stt_cfg = settings.get("stt", {}) if isinstance(settings, dict) else {}
                dev = device or stt_cfg.get("device", "NPU")
                mpath = model_path or stt_cfg.get("openvino_model_path", None)
                cdir = cache_dir or stt_cfg.get("openvino_cache_dir", None)
                ecache = enable_cache if enable_cache is not None else stt_cfg.get("enable_cache", True)
                lang = language or stt_cfg.get("language", "en")
                _openvino_stt_instance = OpenVINOWhisperSTT(
                    model_path=mpath,
                    device=dev,
                    language=lang,
                    cache_dir=cdir,
                    enable_cache=ecache,
                )
    return _openvino_stt_instance


def reset_openvino_stt_engine() -> None:
    """Resets and unloads the singleton OpenVINO STT engine."""
    global _openvino_stt_instance
    with _openvino_stt_lock:
        if _openvino_stt_instance is not None:
            _openvino_stt_instance.stop()
            _openvino_stt_instance = None
