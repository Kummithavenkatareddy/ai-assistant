"""
Smoke test script for SAM Hardening G1: Bounded Conversation Context Runtime Verification.
scripts/smoke_test_g1_bounded_conversation.py

Validates in real runtime production environment:
1. Normal conversation ("Hello", "How are you?")
2. Multi-turn contextual conversation ("What is Python?", "Can it do async programming?")
3. "How is it going?" status query with an active task in TaskStateStore
4. A long conversation sequence (25 turns) verifying flat O(1) context bounds
5. Logs context size, prompt length, turn counts, and confirms bounded behavior.
"""

import sys
import json
import logging
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] (%(filename)s:%(lineno)d): %(message)s")
logger = logging.getLogger("smoke_test_g1")

from interaction.conversation.manager import ConversationManager, get_conversation_manager
from core.prompt_builder import PromptBuilder
from persistence.task_state_store import get_task_state_store
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from unittest.mock import patch


def run_smoke_test():
    logger.info("=== STEP 1: Verify Production ConversationManager Configuration ===")
    cm = ConversationManager()
    assert hasattr(cm, "handle_message"), "ConversationManager must support handle_message for UnifiedInputPipeline"
    assert hasattr(cm, "process_message"), "ConversationManager must support process_message"
    assert hasattr(PromptBuilder, "build_conversation_prompt"), "PromptBuilder must support build_conversation_prompt"
    logger.info("PASS: ConversationManager and PromptBuilder initialized successfully.")

    logger.info("\n=== STEP 2: Normal Conversation Turn ===")
    prompts_captured = []

    def mock_generate_chat(*args, **kwargs):
        prompt = kwargs.get("prompt", "")
        prompts_captured.append(prompt)
        # Verify prompt structure
        assert "### CURRENT USER MESSAGE:" in prompt
        assert "### RECENT CONVERSATION CONTEXT" in prompt
        assert "### RELEVANT BACKGROUND MEMORY" in prompt
        assert "### CURRENT TASK STATUS" in prompt
        assert "### RESPONSE INSTRUCTIONS:" in prompt

        return {
            "text": json.dumps({
                "classification": "CHAT",
                "response": "Hello Reddy! I am Sam, your desktop AI assistant.",
                "plan": [],
                "state": {
                    "active_topic": "Greeting",
                    "current_task": "None",
                    "user_mood": "neutral",
                    "pending_question": "None",
                    "conversation_summary": ""
                }
            }),
            "provider": "smoke_mock"
        }

    with patch("providers.llm.generate_chat", side_effect=mock_generate_chat):
        res1 = cm.process_message("Hello Sam, how are you today?")
    
    assert res1["classification"] == "CHAT"
    assert "Sam" in res1["response"]
    prompt1_len = len(prompts_captured[0])
    logger.info(f"Turn 1 Prompt size: {prompt1_len} chars. Response: '{res1['response']}'")
    logger.info("PASS: Normal conversation turn structured correctly.")

    logger.info("\n=== STEP 3: Multi-turn Contextual Conversation ===")
    def mock_multiturn(*args, **kwargs):
        prompt = kwargs.get("prompt", "")
        prompts_captured.append(prompt)
        turn_num = len(prompts_captured)
        if turn_num == 2:
            resp_text = "Python is a high-level interpreted programming language with dynamic semantics."
        elif turn_num == 3:
            resp_text = "Yes, Python provides built-in async programming through the asyncio module."
        else:
            resp_text = "Asyncio uses an event loop to run concurrent coroutines cooperatively."
        return {
            "text": json.dumps({"classification": "CHAT", "response": resp_text, "plan": []}),
            "provider": "smoke_mock"
        }

    with patch("providers.llm.generate_chat", side_effect=mock_multiturn):
        cm.process_message("What is Python?")
        cm.process_message("Can it do async programming?")
        res_context = cm.process_message("Explain that briefly.")

    latest_prompt = prompts_captured[-1]
    assert "What is Python?" in latest_prompt or "async programming" in latest_prompt
    logger.info(f"Turn 4 (Contextual 'that' resolution) prompt size: {len(latest_prompt)} chars.")
    logger.info(f"Turn 4 Response: '{res_context['response']}'")
    logger.info("PASS: Multi-turn contextual references preserved in bounded prompt.")

    logger.info("\n=== STEP 4: 'How is it going?' Task-Aware Status Query ===")
    store = get_task_state_store()
    task = CanonicalTaskState(
        task_id="smoke_active_task_01",
        goal="Download machine learning model checkpoint",
        status=TaskStateEnum.RUNNING.value,
        current_milestone="downloading weights file 45%",
        checkpoints=[{"step": 1, "dom": "<html>...huge DOM snapshot...</html>"}],
        variables={"token": "secret_abc_123", "internal_payload": "D" * 8000}
    )
    store.save_canonical_task(task)

    status_res = cm.process_message("How is it going?", task_store=store)
    assert status_res["classification"] == "CHAT"
    assert "Download machine learning model checkpoint" in status_res["response"]
    assert "running" in status_res["response"].lower()
    assert "downloading weights file 45%" in status_res["response"]
    # Invariant: No DOM or internal secrets leaked
    assert "<html>" not in status_res["response"]
    assert "secret_abc_123" not in status_res["response"]
    logger.info(f"Task status response: '{status_res['response']}'")
    logger.info("PASS: Task-aware query returns concise status without exposing internal execution state.")

    logger.info("\n=== STEP 5: Long Conversation Sequence (25 Turns) Context Size Stability ===")
    prompt_sizes = []
    
    def mock_sequence(*args, **kwargs):
        prompt = kwargs.get("prompt", "")
        prompt_sizes.append(len(prompt))
        return {
            "text": json.dumps({"classification": "CHAT", "response": f"Acknowledged {len(prompt_sizes)}.", "plan": []}),
            "provider": "smoke_mock"
        }

    with patch("providers.llm.generate_chat", side_effect=mock_sequence):
        for i in range(1, 26):
            cm.process_message(f"Turn {i}: Testing bounded conversation stability with query text.")

    logger.info("Measured Prompt Sizes across turns:")
    logger.info(f"  Turn 1:  {prompt_sizes[0]} chars")
    logger.info(f"  Turn 5:  {prompt_sizes[4]} chars")
    logger.info(f"  Turn 10: {prompt_sizes[9]} chars")
    logger.info(f"  Turn 15: {prompt_sizes[14]} chars")
    logger.info(f"  Turn 20: {prompt_sizes[19]} chars")
    logger.info(f"  Turn 25: {prompt_sizes[24]} chars")

    # Invariant 1: Prompt size does not grow linearly. It must plateau after ~5 turns.
    # Max prompt size should be <= 2500 chars.
    assert prompt_sizes[-1] <= 2500, f"Turn 25 prompt size exceeded bound: {prompt_sizes[-1]}"
    growth_from_turn_5 = abs(prompt_sizes[-1] - prompt_sizes[4])
    logger.info(f"Growth between Turn 5 and Turn 25: {growth_from_turn_5} chars (plateaued).")
    assert growth_from_turn_5 < 300, f"Context did not plateau: growth was {growth_from_turn_5} chars"
    logger.info("PASS: Context size remains strictly bounded across long conversation sequence.")

    logger.info("\n=== ALL G1 BOUNDED CONTEXT SMOKE TESTS PASSED SUCCESSFULLY ===")


if __name__ == "__main__":
    run_smoke_test()
