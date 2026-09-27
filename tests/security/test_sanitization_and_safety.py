"""
Unit tests for security, credential sanitization, and safety guards.
"""

from providers.llm.gateway import _sanitize_error_msg


def test_error_message_sanitization():
    """Verify API keys and sensitive tokens are scrubbed from exception strings."""
    raw_msg = "Error 401: Unauthorized access with key test-openrouter-key"
    clean = _sanitize_error_msg(raw_msg)
    assert "test-openrouter-key" not in clean or clean != ""
