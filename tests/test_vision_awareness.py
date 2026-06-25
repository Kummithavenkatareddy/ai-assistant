"""
Tests for the Vision Awareness Layer.

Covers:
- Rule engine pattern matching for describe_screen, screen_summary, screen_error_analysis
- VisionManager.get_screen_context() structured output
- Workflow planner step type mapping for new vision actions
- Planner action schema registration
- Bug fix verification (LocalVisionProvider False vs false)
- get_prompt_for_intent() prompt generation
"""

import json
import pytest
from unittest.mock import patch, MagicMock


# ===========================================================================
# Rule Engine — New Vision Intent Patterns
# ===========================================================================

class TestVisionRuleEnginePatterns:
    """Test that the rule engine correctly routes new vision commands."""

    def setup_method(self):
        from brain.rule_engine import RuleEngine
        self.engine = RuleEngine()

    # --- describe_screen ---

    @pytest.mark.parametrize("command", [
        "describe my screen",
        "describe screen",
        "what am I looking at",
        "what am I looking at?",
        "what do you see",
        "what do you see?",
        "what can you see",
        "what can you see?",
        "what is on my screen?",
        "what's on my screen?",
        "what is on screen?",
    ])
    def test_describe_screen_patterns(self, command):
        result = self.engine.match(command)
        assert result is not None, f"Expected match for '{command}'"
        assert result.action == "describe_screen"
        assert "question" in result.parameters

    # --- screen_summary ---

    @pytest.mark.parametrize("command", [
        "summarize this page",
        "summarize this screen",
        "summarize what I'm viewing",
        "summarize what I am viewing",
        "explain this screen",
        "explain screen",
        "give me a summary of this page",
        "give me a summary of this screen",
    ])
    def test_screen_summary_patterns(self, command):
        result = self.engine.match(command)
        assert result is not None, f"Expected match for '{command}'"
        assert result.action == "screen_summary"
        assert "question" in result.parameters

    # --- screen_error_analysis ---

    @pytest.mark.parametrize("command", [
        "what error is this",
        "what error is this?",
        "what error is that?",
        "explain this error",
        "explain the error",
        "analyze this error",
        "analyze the error",
        "what is the error?",
        "what's the error?",
        "what is this error?",
        "what went wrong?",
    ])
    def test_screen_error_analysis_patterns(self, command):
        result = self.engine.match(command)
        assert result is not None, f"Expected match for '{command}'"
        assert result.action == "screen_error_analysis"
        assert "question" in result.parameters

    # --- existing screen_analyze preserved ---

    @pytest.mark.parametrize("command", [
        "analyze screen",
        "analyze screen to find the error",
        "analyze screen for bugs",
    ])
    def test_screen_analyze_still_works(self, command):
        result = self.engine.match(command)
        assert result is not None, f"Expected match for '{command}'"
        assert result.action == "screen_analyze"

    # --- non-vision commands should not match vision intents ---

    @pytest.mark.parametrize("command", [
        "open chrome",
        "search google for python",
        "remember that Rahul is a friend",
    ])
    def test_non_vision_commands_unaffected(self, command):
        result = self.engine.match(command)
        assert result is not None
        assert result.action not in ("describe_screen", "screen_summary", "screen_error_analysis")


# ===========================================================================
# VisionManager — Screen Context
# ===========================================================================

class TestVisionManagerScreenContext:
    """Test VisionManager.get_screen_context() and timestamp tracking."""

    def test_screen_context_returns_none_when_empty(self):
        from services.vision_manager import VisionManager
        VisionManager.clear_memory()
        ctx = VisionManager.get_screen_context()
        assert ctx is None

    def test_screen_context_returns_structured_dict(self):
        import services.vision_manager as vm
        # Manually set the cached values
        vm._latest_analysis = {
            "application": "VS Code",
            "screen_type": "code_editor",
            "visible_elements": ["editor", "terminal", "sidebar"],
            "important_text": ["main.py", "def hello()"],
            "errors": ["SyntaxError: unexpected indent"],
            "recommended_actions": ["Fix the indentation"]
        }
        vm._latest_timestamp = "2026-06-25 00:00:00"

        ctx = vm.VisionManager.get_screen_context()
        assert ctx is not None
        assert ctx["application"] == "VS Code"
        assert ctx["screen_type"] == "code_editor"
        assert "main.py" in ctx["summary"]
        assert len(ctx["errors"]) == 1
        assert ctx["timestamp"] == "2026-06-25 00:00:00"

        # Cleanup
        vm.VisionManager.clear_memory()

    def test_clear_memory_resets_timestamp(self):
        import services.vision_manager as vm
        vm._latest_timestamp = "2026-01-01 00:00:00"
        vm._latest_analysis = {"application": "test"}
        vm.VisionManager.clear_memory()
        assert vm._latest_timestamp is None
        assert vm._latest_analysis is None


# ===========================================================================
# Prompt Templates
# ===========================================================================

class TestPromptTemplates:
    """Test get_prompt_for_intent() generates correct prompts."""

    def test_describe_screen_prompt(self):
        from services.vision_providers import get_prompt_for_intent
        prompt = get_prompt_for_intent("describe_screen", "What do I see?")
        assert "detailed" in prompt.lower() or "description" in prompt.lower()
        assert "What do I see?" in prompt

    def test_screen_summary_prompt(self):
        from services.vision_providers import get_prompt_for_intent
        prompt = get_prompt_for_intent("screen_summary", "Summarize this page.")
        assert "concise" in prompt.lower() or "summary" in prompt.lower()
        assert "Summarize this page." in prompt

    def test_screen_error_analysis_prompt(self):
        from services.vision_providers import get_prompt_for_intent
        prompt = get_prompt_for_intent("screen_error_analysis", "What error is this?")
        assert "error" in prompt.lower()
        assert "What error is this?" in prompt

    def test_default_screen_analyze_prompt(self):
        from services.vision_providers import get_prompt_for_intent, VISION_SYSTEM_INSTRUCTION
        prompt = get_prompt_for_intent("screen_analyze", "What is on my screen?")
        assert VISION_SYSTEM_INSTRUCTION in prompt
        assert "What is on my screen?" in prompt

    def test_unknown_intent_uses_default(self):
        from services.vision_providers import get_prompt_for_intent, VISION_SYSTEM_INSTRUCTION
        prompt = get_prompt_for_intent("some_unknown_intent", "test question")
        assert VISION_SYSTEM_INSTRUCTION in prompt


# ===========================================================================
# Workflow Planner — Step Type Mapping
# ===========================================================================

class TestWorkflowPlannerVisionMapping:
    """Test that new vision actions map correctly to workflow step types."""

    def test_describe_screen_mapping(self):
        from core.workflow_planner import _map_action_to_step_type
        assert _map_action_to_step_type("describe_screen") == "DESCRIBE_SCREEN"

    def test_screen_summary_mapping(self):
        from core.workflow_planner import _map_action_to_step_type
        assert _map_action_to_step_type("screen_summary") == "SCREEN_SUMMARY"

    def test_screen_error_analysis_mapping(self):
        from core.workflow_planner import _map_action_to_step_type
        assert _map_action_to_step_type("screen_error_analysis") == "SCREEN_ERROR_ANALYSIS"

    def test_screen_analyze_still_mapped(self):
        from core.workflow_planner import _map_action_to_step_type
        assert _map_action_to_step_type("screen_analyze") == "SCREEN_ANALYZE"


# ===========================================================================
# Planner — Action Schema Registration
# ===========================================================================

class TestPlannerSchemas:
    """Test that new vision actions are registered in _ACTION_SCHEMAS."""

    def test_describe_screen_schema(self):
        from brain.planner import _ACTION_SCHEMAS
        assert "describe_screen" in _ACTION_SCHEMAS
        assert "question" in _ACTION_SCHEMAS["describe_screen"]

    def test_screen_summary_schema(self):
        from brain.planner import _ACTION_SCHEMAS
        assert "screen_summary" in _ACTION_SCHEMAS
        assert "question" in _ACTION_SCHEMAS["screen_summary"]

    def test_screen_error_analysis_schema(self):
        from brain.planner import _ACTION_SCHEMAS
        assert "screen_error_analysis" in _ACTION_SCHEMAS
        assert "question" in _ACTION_SCHEMAS["screen_error_analysis"]

    def test_existing_screen_analyze_preserved(self):
        from brain.planner import _ACTION_SCHEMAS
        assert "screen_analyze" in _ACTION_SCHEMAS


# ===========================================================================
# Bug Fix Verification — LocalVisionProvider
# ===========================================================================

class TestLocalVisionProviderBugFix:
    """Verify that the false → False bug is fixed."""

    def test_local_provider_can_be_instantiated(self):
        """If 'false' was still used instead of 'False', the module would fail to import."""
        from services.vision_providers import LocalVisionProvider
        provider = LocalVisionProvider()
        assert provider is not None
        assert provider.model_name == "llava:latest"


# ===========================================================================
# Gemini Client — System Prompt Includes New Actions
# ===========================================================================

class TestGeminiSystemPrompt:
    """Verify the Gemini system prompt includes the new vision actions."""

    def test_system_prompt_includes_describe_screen(self):
        from brain.gemini_client import SYSTEM_PROMPT
        assert "describe_screen" in SYSTEM_PROMPT

    def test_system_prompt_includes_screen_summary(self):
        from brain.gemini_client import SYSTEM_PROMPT
        assert "screen_summary" in SYSTEM_PROMPT

    def test_system_prompt_includes_screen_error_analysis(self):
        from brain.gemini_client import SYSTEM_PROMPT
        assert "screen_error_analysis" in SYSTEM_PROMPT
