"""
Tests for Memory Policy, Sanitization, and Deduplication (R3).
"""

import pytest
from memory.policy.memory_policy import MemoryPolicy
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from memory.models import MemoryItem, MemoryType, MemoryStatus


@pytest.fixture
def temp_policy(tmp_path):
    db_path = str(tmp_path / "test_policy.db")
    store = AuthoritativeMemoryStore(db_path=db_path)
    policy = MemoryPolicy(store=store)
    return policy, store


def test_memory_policy_rejects_api_keys_and_secrets(temp_policy):
    policy, store = temp_policy

    secret_inputs = [
        "Remember my api_key = sk-1234567890abcdef1234567890abcdef",
        "My token is ghp_1234567890abcdef1234567890abcdef",
        "Remember password = MySecretPassword123!",
        "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.12345678901234567890",
    ]

    for inp in secret_inputs:
        decision = policy.evaluate_input(inp)
        assert decision.should_persist is False
        assert decision.action == "REJECT"
        assert decision.reason == "SENSITIVE_DATA_REJECTED"


def test_memory_policy_ignores_transient_commands(temp_policy):
    policy, store = temp_policy

    transient_inputs = [
        "open spotify",
        "launch chrome",
        "search buses for tomorrow",
        "play jazz music",
        "click the submit button",
        "yes",
        "tomorrow",
    ]

    for inp in transient_inputs:
        decision = policy.evaluate_input(inp)
        assert decision.should_persist is False
        assert decision.action == "IGNORE"
        assert decision.reason == "TRANSIENT_TASK_COMMAND"


def test_memory_policy_explicit_remember_preference(temp_policy):
    policy, store = temp_policy

    decision = policy.evaluate_input("Remember that I prefer dark mode")
    assert decision.should_persist is True
    assert decision.action == "CREATE"
    assert decision.key == "ui.theme"
    assert decision.value == "dark"
    assert decision.memory_type == MemoryType.PREFERENCE


def test_memory_policy_detects_contradiction_and_supersedes(temp_policy):
    policy, store = temp_policy

    # Store initial coffee preference
    initial = store.insert(MemoryItem(
        memory_type=MemoryType.PREFERENCE,
        key="preference.beverage",
        value="coffee",
        content="I prefer coffee",
    ))

    # Evaluate new tea preference
    decision = policy.evaluate_input("I prefer tea now")
    assert decision.should_persist is True
    assert decision.action == "SUPERSEDE"
    assert decision.existing_memory_id == initial.memory_id
    assert decision.value == "tea"


def test_memory_policy_exact_duplicate_ignored(temp_policy):
    policy, store = temp_policy

    # Store initial dark mode
    store.insert(MemoryItem(
        memory_type=MemoryType.PREFERENCE,
        key="ui.theme",
        value="dark",
        content="dark mode",
    ))

    # Evaluate exact same preference again
    decision = policy.evaluate_input("Remember that I prefer dark mode")
    assert decision.should_persist is False
    assert decision.action == "IGNORE"
    assert decision.reason == "EXACT_DUPLICATE_EXISTS"
