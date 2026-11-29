"""
Common VoiceProvider and VoicePipeline Interfaces for Sam.

Defines the polymorphic contract shared by LOCAL, GEMINI, and SARVAM voice transports.
Governing Invariant: Voice providers are ONLY voice I/O and session providers.
They never execute Sam tools, plan tasks, or replace Sam's execution authority.
All transports feed final transcripts into the same Sam V2 execution pipeline via UnifiedInputPipeline.
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from typing import Dict, Any, Optional, Callable
import numpy as np

from interaction.voice.events import VoiceInputEvent


class VoicePipelineError(Exception):
    """Base exception for voice pipeline failures."""
    pass


class CloudVoicePipelineError(VoicePipelineError):
    """Exception raised when Cloud Voice Pipeline fails to initialize or operate."""
    pass


class VoiceInputProvider(ABC):
    """Abstract interface for speech input providers (capturing mic audio and producing transcripts)."""

    @abstractmethod
    def start(self) -> None:
        """Starts capturing audio / listening."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stops capturing audio and releases microphone lock."""
        pass

    @abstractmethod
    def interrupt(self) -> None:
        """Interrupts speech capture or resets turn state."""
        pass

    @abstractmethod
    def receive_audio(self, audio_chunk: bytes | np.ndarray) -> None:
        """Receives an audio frame for speech recognition."""
        pass

    @abstractmethod
    def is_running(self) -> bool:
        """Returns True if the input provider is actively listening."""
        pass

    @abstractmethod
    def health_check(self) -> Dict[str, Any]:
        """Returns status metadata."""
        pass


class VoiceOutputProvider(ABC):
    """Abstract interface for speech output providers (synthesizing and playing speech)."""

    @abstractmethod
    def start(self) -> None:
        """Initializes the output provider and speaker endpoints."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stops the output provider and clears audio buffers."""
        pass

    @abstractmethod
    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """Synthesizes and outputs the given text."""
        pass

    @abstractmethod
    def interrupt(self) -> None:
        """Immediately halts any active speech output and flushes buffers."""
        pass

    @abstractmethod
    def is_speaking(self) -> bool:
        """Returns True if audio is actively being played through speaker."""
        pass

    @abstractmethod
    def health_check(self) -> Dict[str, Any]:
        """Returns status metadata."""
        pass


class VoicePipeline(ABC):
    """
    Abstract Base Class for full-duplex Voice Providers in Sam (combining input & output transports).
    Implemented by LocalVoicePipeline, CloudVoicePipeline (Gemini Live), and SarvamVoicePipeline.
    """

    @property
    @abstractmethod
    def pipeline_type(self) -> str:
        """Returns 'LOCAL' or 'CLOUD'."""
        pass

    @property
    def provider_name(self) -> str:
        """Returns 'LOCAL', 'GEMINI', or 'SARVAM'."""
        return self.pipeline_type

    @abstractmethod
    def start(self) -> None:
        """Starts the voice pipeline and background listener loops."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stops the voice pipeline and releases hardware/network resources."""
        pass

    @abstractmethod
    def interrupt(self) -> None:
        """Interrupts/barges-in on active audio output/speech."""
        pass

    @abstractmethod
    def send_audio(self, audio_chunk: bytes | np.ndarray) -> None:
        """Sends an audio frame to the active voice pipeline."""
        pass

    def receive_audio(self, audio_chunk: bytes | np.ndarray) -> None:
        """Alias for send_audio."""
        self.send_audio(audio_chunk)

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """Speaks response text through this provider's output path."""
        if completed_event:
            completed_event.set()

    def handle_user_transcript(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        """
        Authoritative entry point for final user transcripts to enter UnifiedInputPipeline.
        Returns request_id.
        """
        clean_text = (text or "").strip()
        if not clean_text:
            return ""
        if hasattr(self, "_get_input_pipeline"):
            uip = self._get_input_pipeline()
            meta = {
                "voice_pipeline": self.pipeline_type,
                "provider": getattr(self, "provider_name", self.pipeline_type),
            }
            if metadata:
                meta.update(metadata)
            return uip.submit(source="VOICE", text=clean_text, metadata=meta)
        return ""

    @abstractmethod
    def is_running(self) -> bool:
        """Returns True if the pipeline is actively running."""
        pass

    @abstractmethod
    def health_check(self) -> Dict[str, Any]:
        """Returns structured health and status metadata."""
        pass


# Backward-compatible alias
VoiceProvider = VoicePipeline
