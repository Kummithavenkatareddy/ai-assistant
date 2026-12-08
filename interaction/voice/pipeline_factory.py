"""
Voice Pipeline Factory for Sam.

Provides clean selection between LOCAL, GEMINI, and SARVAM voice implementations.
"""

from __future__ import annotations

import threading
from typing import Optional

from config.settings import get_voice_provider, get_voice_pipeline
from interaction.voice.base_pipeline import VoicePipeline
from providers.voice.cloud_voice import CloudVoicePipeline
from providers.voice.local_voice import LocalVoicePipeline
from providers.voice.sarvam_voice import SarvamVoicePipeline


_active_pipeline_instance: Optional[VoicePipeline] = None
_pipeline_factory_lock = threading.RLock()


def create_voice_pipeline(
    pipeline_type: Optional[str] = None,
    **kwargs
) -> VoicePipeline:
    """
    Factory function selecting the appropriate VoicePipeline implementation.

    Args:
        pipeline_type: 'LOCAL', 'GEMINI' (or 'CLOUD' / 'GEMINI_LIVE'), or 'SARVAM'.
                       If None, reads from get_voice_provider().
        **kwargs: Optional dependency injections.

    Returns:
        VoicePipeline (LocalVoicePipeline, CloudVoicePipeline, or SarvamVoicePipeline).

    Raises:
        ValueError: If pipeline_type is not 'LOCAL', 'GEMINI', 'SARVAM', or 'CLOUD'.
    """
    target = pipeline_type if pipeline_type is not None else get_voice_provider()
    norm = str(target).strip().upper()

    if norm in ("CLOUD", "GEMINI", "GEMINI_LIVE"):
        return CloudVoicePipeline(**kwargs)
    elif norm == "SARVAM":
        return SarvamVoicePipeline(**kwargs)
    elif norm == "LOCAL":
        return LocalVoicePipeline(**kwargs)
    else:
        raise ValueError(f"Invalid voice pipeline: '{target}'. Expected 'LOCAL', 'GEMINI', 'SARVAM', or 'CLOUD'.")


def get_active_voice_pipeline() -> VoicePipeline:
    """Gets or initializes the active singleton VoicePipeline instance."""
    global _active_pipeline_instance
    with _pipeline_factory_lock:
        if _active_pipeline_instance is None:
            _active_pipeline_instance = create_voice_pipeline()
        return _active_pipeline_instance


def set_active_voice_pipeline(pipeline: Optional[VoicePipeline]) -> None:
    """Sets or switches the active singleton VoicePipeline instance."""
    global _active_pipeline_instance
    with _pipeline_factory_lock:
        if _active_pipeline_instance is not None and _active_pipeline_instance.is_running():
            _active_pipeline_instance.stop()
        _active_pipeline_instance = pipeline
