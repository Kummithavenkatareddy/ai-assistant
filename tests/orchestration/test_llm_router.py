"""
Canonical LLM routing and Gemini context-injection tests (migrated from core/llm_router.py).
"""

from types import SimpleNamespace
from unittest.mock import patch

from interaction.routing.layer1_router import Layer1IntentRouter, InteractionType


def test_canonical_layer1_fast_path_matching():
    """Verify canonical Layer1IntentRouter classifies deterministic app commands as TASK."""
    router = Layer1IntentRouter()
    decision = router.classify("open chrome")
    assert decision.interaction_type == InteractionType.TASK


def test_ask_gemini_standard_and_conversation_mode_paths():
    """Verify gemini_client.ask_gemini works with conversation_mode=False and conversation_mode=True."""
    from providers.llm import gemini_client
    from interaction.context import manager as ctx_mgr

    gemini_client.register_gemini_context_builder(ctx_mgr.build_gemini_prompt_context)
    fake_resp = {"text": '{"action": "browser_open", "url": "https://google.com"}'}

    # Standard path (conversation_mode=False)
    std_assistant = SimpleNamespace(conversation_mode=False)
    with patch("services.assistant_manager.assistant", std_assistant, create=True), \
         patch.object(gemini_client.ai, "generate_chat", return_value=fake_resp) as mock_chat:
        res_std = gemini_client.ask_gemini("open google")
        assert res_std is not None
        assert mock_chat.call_args.kwargs["prompt"] == "open google"

    # Optional conversation_mode=True path uses canonical interaction.context.manager helpers
    conv_assistant = SimpleNamespace(conversation_mode=True)
    with patch("services.assistant_manager.assistant", conv_assistant, create=True), \
         patch("interaction.context.manager.format_working_memory_context_for_prompt", return_value="MEM_CTX "), \
         patch("interaction.context.manager.format_conversation_context_for_prompt", return_value="HIST_CTX "), \
         patch.object(gemini_client.ai, "generate_chat", return_value=fake_resp) as mock_chat:
        res_conv = gemini_client.ask_gemini("what about that site?")
        assert res_conv is not None
        sent_prompt = mock_chat.call_args.kwargs["prompt"]
        assert "MEM_CTX " in sent_prompt
        assert "HIST_CTX " in sent_prompt
