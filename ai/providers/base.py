from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, List

class BaseProvider(ABC):
    @abstractmethod
    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Sends a text prompt to the provider.
        Returns a dict with format:
        {
            "text": str,
            "model": str,
            "usage": {
                "prompt_tokens": int,
                "completion_tokens": int,
                "total_tokens": int
            }
        }
        """
        pass

    @abstractmethod
    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Sends a prompt and PIL Image to the provider.
        Returns a dict with format:
        {
            "text": str,
            "model": str,
            "usage": {
                "prompt_tokens": int,
                "completion_tokens": int,
                "total_tokens": int
            }
        }
        """
        pass

    @abstractmethod
    def embeddings(
        self,
        text: str,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generates embeddings for the given text.
        Returns a dict with format:
        {
            "embedding": List[float],
            "model": str,
            "usage": {
                "prompt_tokens": int,
                "total_tokens": int
            }
        }
        """
        pass

    @abstractmethod
    def health(self) -> bool:
        """
        Checks if the provider is reachable and active.
        """
        pass

    @abstractmethod
    def available_models(self) -> List[str]:
        """
        Returns a list of models supported/available by this provider.
        """
        pass
