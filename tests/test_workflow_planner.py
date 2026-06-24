"""
Tests for the WorkflowPlanner — deterministic workflow compiler.

Validates:
- Single commands produce 1-step workflows
- Connector splitting (and, then, and then, followed by, comma)
- IntentRouter + RuleEngine resolution per step
- Static dependency graph construction
- Output key assignment
- Edge cases (empty, whitespace, connectors at boundaries)
"""

from unittest.mock import patch, MagicMock
from core.workflow_planner import build_workflow, _split_on_connectors


# -----------------------------------------------------------------------
# Connector splitting tests
# -----------------------------------------------------------------------

def test_split_single_command():
    result = _split_on_connectors("open chrome")
    assert result == ["open chrome"]


def test_split_and_connector():
    result = _split_on_connectors("open chrome and search youtube")
    assert result == ["open chrome", "search youtube"]


def test_split_then_connector():
    result = _split_on_connectors("open chrome then search youtube")
    assert result == ["open chrome", "search youtube"]


def test_split_and_then_connector():
    """'and then' must be treated as a single connector, not split on 'and'."""
    result = _split_on_connectors("open chrome and then search youtube")
    assert result == ["open chrome", "search youtube"]


def test_split_followed_by_connector():
    result = _split_on_connectors("open chrome followed by search youtube")
    assert result == ["open chrome", "search youtube"]


def test_split_comma_connector():
    result = _split_on_connectors("open chrome, search youtube")
    assert result == ["open chrome", "search youtube"]


def test_split_three_segments():
    result = _split_on_connectors("open chrome and search youtube then open spotify")
    assert len(result) == 3
    assert result[0] == "open chrome"
    assert result[1] == "search youtube"
    assert result[2] == "open spotify"


def test_split_empty_string():
    assert _split_on_connectors("") == []
    assert _split_on_connectors("   ") == []


# -----------------------------------------------------------------------
# Full workflow build tests
# -----------------------------------------------------------------------

def test_build_workflow_single_intent_router_command():
    """Single 'open chrome' command → 1-step workflow with IntentRouter match."""
    workflow = build_workflow("open chrome")
    assert len(workflow) == 1
    assert workflow[0]["step_id"] == 1
    assert workflow[0]["type"] == "OPEN_APP"
    assert workflow[0]["params"]["app"] == "chrome"
    assert workflow[0]["depends_on"] == []
    assert workflow[0]["status"] == "PENDING"
    assert "_resolved_intent" in workflow[0]


def test_build_workflow_single_system_action():
    """Single 'mute' command → 1-step SYSTEM_ACTION workflow."""
    workflow = build_workflow("mute")
    assert len(workflow) == 1
    assert workflow[0]["type"] == "SYSTEM_ACTION"
    assert workflow[0]["params"]["action"] == "mute"
    assert workflow[0]["depends_on"] == []


def test_build_workflow_two_step_with_dependency():
    """'Open Chrome and search youtube' → 2 steps, search depends on chrome."""
    workflow = build_workflow("open chrome and search youtube")
    assert len(workflow) == 2

    step1 = workflow[0]
    step2 = workflow[1]

    assert step1["step_id"] == 1
    assert step1["type"] == "OPEN_APP"
    assert step1["params"]["app"] == "chrome"
    assert step1["depends_on"] == []
    assert step1["output_key"] == "app_chrome"

    assert step2["step_id"] == 2
    assert step2["type"] == "BROWSER_SEARCH"
    assert step2["depends_on"] == [1]  # depends on chrome launch


def test_build_workflow_three_steps_mixed():
    """'Open Chrome then search YouTube then open Spotify' → 3 steps, correct dependencies."""
    workflow = build_workflow("open chrome then search youtube then open spotify")
    assert len(workflow) == 3

    # Step 1: open chrome (independent)
    assert workflow[0]["type"] == "OPEN_APP"
    assert workflow[0]["depends_on"] == []

    # Step 2: search youtube (depends on chrome)
    assert workflow[1]["type"] == "BROWSER_SEARCH"
    assert workflow[1]["depends_on"] == [1]

    # Step 3: open spotify (independent — not browser-dependent)
    assert workflow[2]["type"] == "OPEN_APP"
    assert workflow[2]["depends_on"] == []


def test_build_workflow_independent_steps():
    """'Open Spotify and volume up' → 2 independent steps."""
    workflow = build_workflow("open spotify and volume up")
    assert len(workflow) == 2
    assert workflow[0]["depends_on"] == []
    assert workflow[1]["depends_on"] == []


def test_build_workflow_empty_input():
    assert build_workflow("") == []
    assert build_workflow("   ") == []
    assert build_workflow(None) == []


def test_build_workflow_step_ids_are_sequential():
    """Step IDs must be sequential starting from 1."""
    workflow = build_workflow("open chrome and open spotify and mute")
    ids = [s["step_id"] for s in workflow]
    assert ids == [1, 2, 3]


def test_build_workflow_all_steps_start_pending():
    """All steps must have status PENDING at creation time."""
    workflow = build_workflow("open chrome and search youtube")
    for step in workflow:
        assert step["status"] == "PENDING"


def test_build_workflow_gemini_fallback_type():
    """Unrecognized commands get type GEMINI_FALLBACK."""
    workflow = build_workflow("do something weird")
    assert len(workflow) == 1
    assert workflow[0]["type"] == "GEMINI_FALLBACK"
