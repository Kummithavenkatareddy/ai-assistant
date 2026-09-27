"""
Abstract Base Classes for Wake Word Detection in Sam.
"""

from abc import ABC, abstractmethod
from typing import Dict, Any, Optional
import numpy as np


class WakeDetector(ABC):
    """
    Abstract contract for wake-word detectors.

    Responsibilities:
    - Process 16kHz mono audio frames.
    - Report candidate or confirmed wake events.
    - Never execute commands, never invoke UnifiedInputPipeline, never call AI models.
    """

    @abstractmethod
    def start(self) -> bool:
        """Initializes detector resources and returns True if successful."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Releases detector resources and closes model sessions."""
        pass

    @abstractmethod
    def feed_audio(self, audio: np.ndarray) -> Optional[Dict[str, Any]]:
        """
        Processes a chunk of 16kHz mono audio.
        Returns a dictionary describing the event if an activation occurs, or None.
        """
        pass

    @abstractmethod
    def reset(self) -> None:
        """Resets internal feature and prediction buffers."""
        pass

    @abstractmethod
    def health_check(self) -> Dict[str, Any]:
        """Returns diagnostic status report."""
        pass
