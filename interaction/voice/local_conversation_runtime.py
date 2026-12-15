"""
Local Conversational Model Runtime for Sam (Phase 2D - Qwen3-4B-Instruct-2507).
services/voice/local_conversation_runtime.py

Manages the lifecycle, persistent residency, inference, streaming, and cooperative cancellation
for the canonical local conversational model: Qwen3-4B-Instruct-2507 running on OpenVINO GenAI.

Key Guarantees:
1. Single model load residency: Loaded once on demand or at startup; stays resident in memory.
2. Fast, low-precision inference: Uses INT4 OpenVINO representation (~2.1 GB) on Intel Arc GPU/CPU.
3. Non-thinking conversational style: Strips <think> blocks and formatting for speech (Kokoro TTS).
4. Native cancellation: Hooks CancellationToken directly into openvino_genai streamer callback.
5. Fallback-ready: Raises LocalInferenceError on uninitialized/failed runtime to trigger cloud fallback.
"""

from __future__ import annotations

import os
import re
import sys
import time
import socket
import threading
from typing import Optional, Dict, Any, List, Callable, Union

from logs.logger import logger
from events.state import emit_event
from core.exceptions import LocalInferenceError
from core.cancellation.token import CancellationToken
from config.settings import (
    get_local_conversation_model_name,
    get_local_conversation_model_repo,
    get_local_conversation_model_path,
    get_local_conversation_device,
)

# Canonical model identifiers
CANONICAL_MODEL_NAME = "Qwen3-4B-Instruct-2507"
DEFAULT_REPO_ID = "anubhav200/Qwen3-4B-Instruct-2507-openvino-int4"


def clean_thinking_tags(text: str) -> str:
    """Removes <think>...</think> reasoning blocks from Qwen3 / reasoning model output."""
    if not text:
        return ""
    if "</think>" in text:
        after_think = text.split("</think>")[-1].strip()
        if after_think:
            return after_think
    cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", text).strip()
    return cleaned if cleaned else text.strip()


def clean_speech_output(text: str) -> str:
    """
    Cleans and normalizes LLM output into speech-friendly conversational prose for Kokoro TTS:
    - Strips <think> reasoning tags
    - Strips markdown tables, code syntax blocks, and URLs
    - Normalizes bold/italics markers and excessive whitespace
    """
    if not text:
        return ""

    # 1. Strip think blocks
    text = clean_thinking_tags(text)

    # 2. Strip code fences (```...```)
    text = re.sub(r"```[\w]*\n?([\s\S]*?)```", r"\1", text)

    # 3. Strip markdown tables (| col1 | col2 |)
    text = re.sub(r"\|[^\n]+\|", "", text)
    text = re.sub(r"\n[-:| ]+\n", "\n", text)

    # 4. Remove bold / italics
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    text = re.sub(r"__([^_]+)__", r"\1", text)
    text = re.sub(r"_([^_]+)_", r"\1", text)

    # 5. Clean headers (e.g. ### Heading -> Heading)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)

    # 6. Remove raw URLs
    text = re.sub(r"https?://\S+", "", text)

    # 7. Collapse excessive whitespace and line breaks
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


class LocalConversationRuntime:
    """
    Singleton runtime owning the persistent OpenVINO LLMPipeline for Qwen3-4B-Instruct-2507.
    """

    _instance: Optional["LocalConversationRuntime"] = None
    _singleton_lock = threading.Lock()

    def __init__(
        self,
        model_path: Optional[str] = None,
        model_name: Optional[str] = None,
        repo_id: Optional[str] = None,
        device: Optional[str] = None,
        fallback_devices: Optional[List[str]] = None,
    ) -> None:
        self.model_name = model_name or get_local_conversation_model_name()
        self.repo_id = repo_id or get_local_conversation_model_repo()
        self.model_path = os.path.abspath(model_path or get_local_conversation_model_path())
        
        self.requested_device = (device or get_local_conversation_device()).strip().upper()
        self.active_device = self.requested_device
        self.fallback_devices = fallback_devices or (["CPU"] if self.requested_device != "CPU" else [])

        self._pipeline = None
        self._is_loaded = False
        self._is_initializing = False
        self._lock = threading.Lock()
        self._inference_cond = threading.Condition()
        self._pipeline_busy = False
        self._active_generations = 0
        self._queued_generations = 0
        self._max_queued_generations = 2
        self._rejected_busy_count = 0
        self._overlap_timeout_count = 0
        self._cancelled_generations = 0
        self._active_cancel_token: Optional[CancellationToken] = None
        self._load_duration_sec: float = 0.0
        self._last_error: Optional[str] = None
        self._last_generation_ms: float = 0.0
        self._generation_count: int = 0

    @classmethod
    def get_instance(cls) -> "LocalConversationRuntime":
        """Returns the process-wide singleton instance."""
        if cls._instance is None:
            with cls._singleton_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Resets the singleton instance (used for unit test isolation)."""
        with cls._singleton_lock:
            cls._instance = None

    @property
    def is_loaded(self) -> bool:
        return self._is_loaded

    def is_ready(self) -> bool:
        return self._is_loaded and self._pipeline is not None

    def get_status(self) -> Dict[str, Any]:
        """Returns non-blocking conversational runtime status and timing telemetry."""
        with self._inference_cond:
            busy = self._pipeline_busy
            active = self._active_generations
            queued = self._queued_generations
            max_queued = self._max_queued_generations
            rejected_busy = self._rejected_busy_count
            overlap_timeouts = self._overlap_timeout_count
            cancelled_gens = self._cancelled_generations
        return {
            "model_name": self.model_name,
            "requested_device": self.requested_device,
            "active_device": self.active_device,
            "is_loaded": self._is_loaded,
            "is_initializing": self._is_initializing,
            "has_artifacts": self.has_model_artifacts(),
            "load_duration_sec": round(self._load_duration_sec, 3),
            "last_generation_ms": round(self._last_generation_ms, 2),
            "generation_count": self._generation_count,
            "pipeline_busy": busy,
            "active_generations": active,
            "queued_generations": queued,
            "max_queued_generations": max_queued,
            "rejected_busy_count": rejected_busy,
            "overlap_timeout_count": overlap_timeouts,
            "cancelled_generations": cancelled_gens,
            "last_error": self._last_error,
        }

    def drain_active_generation(self, timeout_s: float = 2.0) -> bool:
        """Cancels any active generation token and waits boundedly for pipeline release."""
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        with self._inference_cond:
            tok = self._active_cancel_token
            if tok is not None and hasattr(tok, "cancel") and not getattr(tok, "is_cancelled", False):
                try:
                    tok.cancel("OpenVINO pipeline drain requested")
                except Exception:
                    pass
            while self._pipeline_busy:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._inference_cond.wait(timeout=min(0.05, rem))
            return True

    def warmup_async(self, reason: str = "wake_activation") -> bool:
        """Starts non-blocking background initialization once without stalling audio capture."""
        if self._is_loaded and self._pipeline is not None:
            return True
        if self._is_initializing:
            return False
        if not self.has_model_artifacts():
            return False
        with self._lock:
            if self._is_loaded and self._pipeline is not None:
                return True
            if self._is_initializing:
                return False
            self._is_initializing = True

        def _bg() -> None:
            try:
                logger.info(f"[LocalConversationRuntime] Background warmup started (reason={reason})...")
                self.initialize()
            except Exception as exc:
                logger.debug(f"[LocalConversationRuntime] Background warmup note: {exc}")
            finally:
                self._is_initializing = False

        threading.Thread(target=_bg, name="LocalConvWarmupThread", daemon=True).start()
        return True

    def has_model_artifacts(self) -> bool:
        """Verifies if the required OpenVINO model artifacts are present on disk."""
        if not os.path.isdir(self.model_path):
            return False
        
        xml_path = os.path.join(self.model_path, "openvino_model.xml")
        bin_path = os.path.join(self.model_path, "openvino_model.bin")
        return os.path.isfile(xml_path) and os.path.isfile(bin_path)

    def setup_model(
        self,
        repo_id: Optional[str] = None,
        target_dir: Optional[str] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
    ) -> bool:
        """
        Automatically downloads the OpenVINO INT4 model artifacts from Hugging Face Hub.
        Subsequent launches reuse the cached model.
        """
        target = target_dir or self.model_path
        target_repo = repo_id or self.repo_id

        if self.has_model_artifacts():
            logger.info(f"[LocalConversationRuntime] Model artifacts already present at {target}.")
            return True

        logger.info(
            f"[LocalConversationRuntime] Starting automatic download of '{target_repo}' to '{target}'..."
        )
        if progress_callback:
            progress_callback(0.0, f"Connecting to Hugging Face Hub for {target_repo}...")

        # 1. Verify network connectivity
        try:
            socket.create_connection(("huggingface.co", 443), timeout=5.0)
        except Exception as net_err:
            logger.error(f"[LocalConversationRuntime] Network unreachable: {net_err}")
            if progress_callback:
                progress_callback(0.0, f"Network check failed: {net_err}")
            return False

        # 2. Download via huggingface_hub
        try:
            from huggingface_hub import snapshot_download

            os.makedirs(target, exist_ok=True)
            snapshot_download(
                repo_id=target_repo,
                local_dir=target,
                allow_patterns=[
                    "*.xml",
                    "*.bin",
                    "*.json",
                    "*.jinja",
                    "*.txt",
                ],
                local_dir_use_symlinks=False,
            )

            # 3. Verify presence of required files
            if not self.has_model_artifacts():
                logger.error(f"[LocalConversationRuntime] Verification failed: missing model files in {target}")
                return False

            logger.info(f"[LocalConversationRuntime] Model setup completed successfully in {target}.")
            if progress_callback:
                progress_callback(1.0, "Model files verified and ready.")
            return True

        except Exception as exc:
            logger.error(f"[LocalConversationRuntime] Model download failed: {exc}")
            if progress_callback:
                progress_callback(0.0, f"Download error: {exc}")
            return False

    def initialize(self, force: bool = False) -> bool:
        """
        Loads the Qwen3-4B-Instruct-2507 model into memory ONCE.
        Subsequent calls immediately return True without re-allocating.
        """
        with self._lock:
            if self._is_loaded and not force:
                return True
            self._is_initializing = True
            self._last_error = None

            emit_event("LOCAL_CONVERSATION_MODEL_INITIALIZING", {
                "model": self.model_name,
                "device": self.requested_device,
                "path": self.model_path,
            })

            # Check if model files exist; attempt setup if missing
            if not self.has_model_artifacts():
                logger.warning(
                    f"[LocalConversationRuntime] Model files not found at {self.model_path}. "
                    f"Attempting automatic setup..."
                )
                setup_ok = self.setup_model()
                if not setup_ok:
                    err_msg = f"Model artifacts missing at {self.model_path} and setup failed."
                    self._last_error = err_msg
                    self._is_initializing = False
                    logger.error(f"[LocalConversationRuntime] {err_msg}")
                    emit_event("LOCAL_CONVERSATION_MODEL_FAILED", {
                        "model": self.model_name,
                        "error": err_msg,
                    })
                    return False

            t0 = time.time()
            try:
                import openvino_genai as ov_genai
            except ImportError as imp_err:
                err_msg = f"openvino_genai not installed: {imp_err}"
                self._last_error = err_msg
                self._is_initializing = False
                logger.error(f"[LocalConversationRuntime] {err_msg}")
                emit_event("LOCAL_CONVERSATION_MODEL_FAILED", {
                    "model": self.model_name,
                    "error": err_msg,
                })
                return False

            # Attempt load on requested device, fallback on error
            load_devices = [self.requested_device] + [
                d for d in self.fallback_devices if d != self.requested_device
            ]
            pipeline = None
            last_err = None

            for dev in load_devices:
                try:
                    logger.info(
                        f"[LocalConversationRuntime] Compiling and loading {self.model_name} on device='{dev}'..."
                    )
                    pipeline = ov_genai.LLMPipeline(self.model_path, device=dev)
                    self.active_device = dev
                    logger.info(f"[LocalConversationRuntime] Successfully loaded on '{dev}'.")
                    break
                except Exception as dev_err:
                    logger.warning(
                        f"[LocalConversationRuntime] Failed to load on '{dev}': {dev_err}. Trying fallback..."
                    )
                    last_err = dev_err

            if pipeline is None:
                err_msg = f"Failed to initialize LLMPipeline on devices {load_devices}: {last_err}"
                self._last_error = err_msg
                self._is_initializing = False
                logger.error(f"[LocalConversationRuntime] {err_msg}")
                emit_event("LOCAL_CONVERSATION_MODEL_FAILED", {
                    "model": self.model_name,
                    "error": str(last_err),
                })
                return False

            self._pipeline = pipeline
            self._is_loaded = True
            self._is_initializing = False
            self._load_duration_sec = time.time() - t0

            logger.info(
                f"[LocalConversationRuntime] Model '{self.model_name}' resident in memory "
                f"(device={self.active_device}, load_time={self._load_duration_sec:.2f}s)."
            )
            emit_event("LOCAL_CONVERSATION_MODEL_READY", {
                "model": self.model_name,
                "device": self.active_device,
                "load_duration_sec": self._load_duration_sec,
            })
            return True

    def generate(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        max_new_tokens: int = 512,
        temperature: float = 0.3,
        cancellation_token: Optional[CancellationToken] = None,
        streamer_callback: Optional[Callable[[str], None]] = None,
        wait_timeout: Optional[float] = None,
    ) -> str:
        """
        Executes text generation using the resident OpenVINO model.
        Serializes pipeline access with a bounded wait queue so overlapping caller
        timeouts never invoke OpenVINO ContinuousBatchingPipeline concurrently.
        Cooperatively halts and returns empty text if cancelled.
        """
        if not self.is_ready():
            # Try lazy initialization once
            if not self.initialize():
                raise LocalInferenceError(
                    f"Local conversation model '{self.model_name}' is not ready and initialization failed."
                )

        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            with self._inference_cond:
                self._cancelled_generations += 1
            logger.info("[LocalConversationRuntime] Generation skipped due to prior cancellation.")
            emit_event("LOCAL_CONVERSATION_GENERATION_CANCELLED", {
                "model": self.model_name,
                "reason": cancellation_token.cancellation_reason,
            })
            return ""

        wait_budget_s = float(wait_timeout if wait_timeout is not None else 2.5)
        wait_deadline = time.monotonic() + max(0.0, wait_budget_s)
        with self._inference_cond:
            if self._pipeline_busy:
                if self._queued_generations >= self._max_queued_generations:
                    self._rejected_busy_count += 1
                    raise LocalInferenceError(
                        f"Local OpenVINO pipeline queue full (queued={self._queued_generations}/{self._max_queued_generations})."
                    )
                self._queued_generations += 1
                try:
                    while self._pipeline_busy:
                        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                            self._cancelled_generations += 1
                            emit_event("LOCAL_CONVERSATION_GENERATION_CANCELLED", {
                                "model": self.model_name,
                                "reason": cancellation_token.cancellation_reason,
                            })
                            return ""
                        rem = wait_deadline - time.monotonic()
                        if rem <= 0:
                            self._overlap_timeout_count += 1
                            raise LocalInferenceError(
                                "Local OpenVINO pipeline busy draining prior generation; refusing concurrent inference."
                            )
                        self._inference_cond.wait(timeout=min(0.05, rem))
                finally:
                    self._queued_generations = max(0, self._queued_generations - 1)

            if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                self._cancelled_generations += 1
                emit_event("LOCAL_CONVERSATION_GENERATION_CANCELLED", {
                    "model": self.model_name,
                    "reason": cancellation_token.cancellation_reason,
                })
                return ""

            self._pipeline_busy = True
            self._active_generations += 1
            self._active_cancel_token = cancellation_token

        t0 = time.time()
        emit_event("LOCAL_CONVERSATION_GENERATION_STARTED", {
            "model": self.model_name,
            "device": self.active_device,
            "prompt_length": len(prompt),
        })

        # Format input with instructions
        if system_instruction:
            full_input = f"<|im_start|>system\n{system_instruction}<|im_end|>\n<|im_start|>user\n{prompt}<|im_end|>\n<|im_start|>assistant\n"
        else:
            full_input = prompt

        cancelled = False

        def _streaming_callback(chunk: str) -> bool:
            nonlocal cancelled
            if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                cancelled = True
                return True  # Signals openvino_genai to halt generation
            if streamer_callback:
                try:
                    streamer_callback(chunk)
                except Exception:
                    pass
            return False

        try:
            try:
                import openvino_genai as ov_genai
                config = ov_genai.GenerationConfig()
                config.max_new_tokens = max_new_tokens
                config.temperature = temperature
                config.do_sample = temperature > 0.0

                result = self._pipeline.generate(
                    full_input,
                    generation_config=config,
                    streamer=_streaming_callback,
                )
                raw_text = str(result)
            except Exception as gen_err:
                if cancelled or (cancellation_token and getattr(cancellation_token, "is_cancelled", False)):
                    with self._inference_cond:
                        self._cancelled_generations += 1
                    logger.info("[LocalConversationRuntime] Generation aborted on cancellation.")
                    emit_event("LOCAL_CONVERSATION_GENERATION_CANCELLED", {
                        "model": self.model_name,
                        "reason": "cancellation_requested",
                    })
                    return ""
                logger.error(f"[LocalConversationRuntime] Inference error: {gen_err}")
                raise LocalInferenceError(f"Inference failed on '{self.model_name}': {gen_err}") from gen_err

            if cancelled or (cancellation_token and getattr(cancellation_token, "is_cancelled", False)):
                with self._inference_cond:
                    self._cancelled_generations += 1
                logger.info("[LocalConversationRuntime] Generation cancelled mid-stream.")
                emit_event("LOCAL_CONVERSATION_GENERATION_CANCELLED", {
                    "model": self.model_name,
                    "reason": "cancellation_requested",
                })
                return ""

            # Post-process for speech
            clean_text = clean_speech_output(raw_text)
            duration_ms = (time.time() - t0) * 1000
            self._last_generation_ms = duration_ms
            self._generation_count += 1

            emit_event("LOCAL_CONVERSATION_GENERATION_COMPLETED", {
                "model": self.model_name,
                "device": self.active_device,
                "latency_ms": duration_ms,
                "output_length": len(clean_text),
            })

            return clean_text
        finally:
            with self._inference_cond:
                self._pipeline_busy = False
                self._active_generations = max(0, self._active_generations - 1)
                self._active_cancel_token = None
                self._inference_cond.notify_all()

    def smoke_test(self, test_prompt: str = "Explain what an event loop is in simple terms.") -> str:
        """Interactive/CLI smoke test verifying model residency and inference."""
        print(f"--- Smoke Test: {self.model_name} ---")
        print(f"Model Path: {self.model_path}")
        print(f"Device: {self.active_device}")
        
        ok = self.initialize()
        if not ok:
            return f"FAILED: Could not initialize model at {self.model_path}"

        print(f"Running generation for prompt: '{test_prompt}'...")
        t0 = time.time()
        output = self.generate(
            prompt=test_prompt,
            system_instruction="You are SAM, a fast, capable, and concise personal AI desktop assistant for Windows. The user's preferred name is Venkata Reddy. Respond in 2-3 clear sentences.",
        )
        dur = time.time() - t0
        print(f"\nResponse ({dur:.2f}s):\n{output}\n")
        return output


def get_local_conversation_runtime() -> LocalConversationRuntime:
    """Canonical accessor for LocalConversationRuntime singleton."""
    return LocalConversationRuntime.get_instance()
