"""
Abstract base class for vision providers.

All concrete providers must implement these methods. The VisionManager
delegates to the active provider via this interface.
"""

from abc import ABC, abstractmethod
from typing import List
from PIL import Image
from contracts.vision import DetectedElement


class VisionProviderBase(ABC):
    """Base interface for all vision analysis providers."""

    @abstractmethod
    def analyze(self, image: Image.Image, prompt: str) -> str:
        """
        Sends the image and a system+user prompt to the model.
        Returns the raw text response from the model.
        """
        pass

    @abstractmethod
    def answer(self, question: str, image: Image.Image) -> str:
        """
        Answers a free-form visual question about the image.
        Returns a natural-language answer string.
        """
        pass

    @abstractmethod
    def find_element(self, image: Image.Image, query: str) -> List[DetectedElement]:
        """
        Locates UI elements matching the query in the image.
        Returns a list of DetectedElement with bounding boxes and labels.
        """
        pass
