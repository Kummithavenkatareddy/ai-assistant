import sys

class samError(Exception):
    """Base exception for sam AI Assistant errors."""
    def __init__(self, message: str, user_message: str = "An unexpected error occurred.", root_cause: Exception = None):
        super().__init__(message)
        self.user_message = user_message
        self.root_cause = root_cause
        self.stack_trace = sys.exc_info()[2]


class AppLaunchError(samError):
    """Raised when an application fails to launch or verify."""
    pass


class IntentResolutionError(samError):
    """Raised when intent router or LLMs fail to resolve commands."""
    pass


class WorkflowError(samError):
    """Raised when a workflow execution encounters a critical step failure."""
    pass


class BrowserError(samError):
    """Raised when Playwright browser automation fails."""
    pass


class WhatsAppError(samError):
    """Raised when WhatsApp Web messaging fails or logs out."""
    pass


class SpeechError(samError):
    """Raised when speech recognition, VAD, or TTS fails."""
    pass


class LocalInferenceError(samError):
    """Raised when local model inference fails (OOM, load error, generation error).
    The LLM router catches this to trigger cloud fallback."""
    pass


class ElementNotFoundError(samError):
    """Raised when a UI element is not found during Native/UIA control lookup."""
    pass

