"""
Regression Tests for Web Search Routing and Laya Dtype Resilience.
tests/workflows/test_search_routing.py

Verifies:
1. Explicit web search commands ("search recent malayalam movies", "look up tech news", etc.)
   route to TASK / browser_search and invoke approved 'browser.search' tool.
2. Ordinary conversational questions ("what is the capital of France?", etc.) remain on CHAT.
3. ExecutiveAgent maps 'browser_search' and aliases to 'browser.search'.
4. BrowserSearchTool returns grounded results via BrowserTaskManager instead of disclaimers.
5. Laya classifier handles BF16/Float mismatch recovery during warmup/inference.
"""

import pytest
from unittest.mock import MagicMock, patch

from interaction.routing.layer1_router import Layer1IntentRouter
from contracts.decision_routing import InteractionType
from orchestration.fast_path.rule_engine import RuleEngine
from capabilities.browser.tools import BrowserSearchTool
from contracts.action_result import ExecutionStatus, VerificationStatus


# ==============================================================================
# 1. Explicit Search Commands Route to Action / Task
# ==============================================================================

@pytest.mark.parametrize("search_command, expected_query", [
    ("search recent malayalam movies", "recent malayalam movies"),
    ("search for quantum computing", "quantum computing"),
    ("search google for weather in Tokyo", "weather in Tokyo"),
    ("look up latest tech news", "latest tech news"),
    ("find recent AI research papers", "AI research papers"),
    ("latest news on SpaceX", "SpaceX"),
    ("latest news about artificial intelligence", "artificial intelligence"),
    ("google today's gold price", "today's gold price"),
])
def test_explicit_search_commands_layer1_canonical(search_command, expected_query):
    """
    Verifies that Layer1IntentRouter classifies explicit search commands as TASK.
    """
    decision = Layer1IntentRouter().classify(search_command)
    assert decision.interaction_type == InteractionType.TASK


@pytest.mark.parametrize("search_command", [
    "search recent malayalam movies",
    "search for quantum computing",
    "look up latest tech news",
    "find recent AI papers",
    "latest news on SpaceX",
    "google today's weather",
])
def test_explicit_search_commands_layer1_router(search_command):
    """
    Verifies that Layer1IntentRouter routes explicit search commands to TASK
    even if Laya inference is unavailable.
    """
    router = Layer1IntentRouter()
    # Mock Laya to simulate failure or fallback
    with patch("interaction.routing.layer1_router.get_laya_classifier") as mock_laya_factory:
        mock_laya = MagicMock()
        mock_laya._load_error = "Inference disabled for test"
        mock_laya_factory.return_value = mock_laya

        decision = router.route_interaction(search_command, session_id="test_sess")
        assert decision.interaction_type == InteractionType.TASK
        assert decision.confidence >= 0.85


# ==============================================================================
# 2. Ordinary Conversational / Informational Questions Remain CHAT
# ==============================================================================

@pytest.mark.parametrize("chat_utterance", [
    "what is the capital of France?",
    "who was Albert Einstein?",
    "why is the sky blue?",
    "how does photosynthesis work?",
    "tell me a joke",
    "can you help me with Python?",
    "hello how are you today?",
    "good morning",
])
def test_ordinary_informational_questions_remain_chat(chat_utterance):
    """
    Verifies that general informational questions and conversational queries
    without explicit search commands route to CHAT and are not routed to web search.
    """
    router = Layer1IntentRouter()
    with patch("interaction.routing.layer1_router.get_laya_classifier") as mock_laya_factory:
        mock_laya = MagicMock()
        mock_laya._load_error = "Inference disabled for test"
        mock_laya_factory.return_value = mock_laya

        decision = router.route_interaction(chat_utterance, session_id="test_sess")
        assert decision.interaction_type == InteractionType.CHAT


# ==============================================================================
# 3. Canonical Tool Registry Mapping to 'browser.search'
# ==============================================================================

def test_canonical_registry_contains_browser_search_tool():
    """Verifies canonical ToolRegistry registers 'browser.search'."""
    from bootstrap.capabilities import create_default_tool_registry

    registry = create_default_tool_registry()
    tool = registry.get("browser.search")
    assert tool is not None
    assert tool.name == "browser.search"


# ==============================================================================
# 4. Grounded Search Execution via BrowserTaskManager
# ==============================================================================

def test_browser_search_tool_executes_grounded_search():
    """
    Verifies BrowserSearchTool delegates to BrowserTaskManager and returns
    verified grounded execution success rather than a generic disclaimer.
    """
    tool = BrowserSearchTool()

    mock_btm = MagicMock()
    mock_task_res = MagicMock()
    mock_task_res.verified = True
    mock_task_res.summary = "Found top 5 Malayalam movies: Aavesham, Manjummel Boys, Premalu..."
    mock_task_res.extracted_data = [
        {"title": "Aavesham", "year": "2024"},
        {"title": "Manjummel Boys", "year": "2024"},
    ]
    mock_btm.execute_goal.return_value = mock_task_res

    with patch("capabilities.browser.task_manager.BrowserTaskManager.get_instance", return_value=mock_btm):
        result = tool.execute({"query": "recent malayalam movies", "site": "google"})

    assert result.success is True
    assert result.verified is True
    assert "Found top 5 Malayalam movies" in result.message
    assert result.data["query"] == "recent malayalam movies"
    assert result.data["results"] is not None


# ==============================================================================
# 5. Laya BF16 / Float Mismatch Resilience
# ==============================================================================

def test_laya_classifier_recovers_from_bf16_float_mismatch():
    """
    Verifies that when a forward pass raises a BFloat16/Float mismatch RuntimeError,
    LayaIntentClassifier dynamically harmonizes the model parameters to float32
    and successfully completes inference.
    """
    from interaction.routing.laya_classifier import LayaIntentClassifier

    classifier = LayaIntentClassifier()

    mock_agent = MagicMock()
    mock_model = MagicMock()
    mock_agent.model = mock_model

    # First call raises BFloat16 / Float mismatch, second call succeeds
    mock_agent.predict.side_effect = [
        RuntimeError("expected scalar type BFloat16 but found Float"),
        {
            "answers": {
                "intent": {
                    "choice": "TASK",
                    "confidence": 0.92,
                    "probabilities": {"TASK": 0.92, "CHAT": 0.08}
                }
            },
            "model": "laya-rl-agent"
        }
    ]

    classifier._agent = mock_agent
    classifier._is_loaded = True
    classifier._device = "cpu"

    res = classifier.classify("search recent malayalam movies")

    assert res.interaction_type == InteractionType.TASK
    assert res.confidence == 0.92
    assert res.fallback_used is False
    # Verified that model.to(dtype=torch.float32) was called to harmonize weights
    mock_model.to.assert_called_once()
