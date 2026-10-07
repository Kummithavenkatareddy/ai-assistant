"""
Controlled Runtime Validation Script for Phase 3: Authoritative Execution Routing.

Performs live runtime validation for:
1. "Open browser."
2. "Open Spotify."
3. a WhatsApp workflow ("Send Rahul a WhatsApp message saying hello")
4. a conversational question ("What is the capital of Japan?")
5. a pending WhatsApp task followed by "Open Spotify."
"""

import os
import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from unittest.mock import MagicMock, patch

from core.orchestrator import get_orchestrator, OrchestrationDecisionType, ExecutionRoute
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.unified_input_pipeline import UnifiedInputPipeline


def run_phase3_runtime_validation():
    print("=" * 75)
    print("PHASE 3 CONTROLLED RUNTIME VALIDATION: AUTHORITATIVE EXECUTION ROUTING")
    print("=" * 75)

    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()
    pim.clear()

    # Case 1: "Open browser."
    print("\n[Case 1] User utterance: 'Open browser.'")
    dec1 = orchestrator.process_turn("Open browser.", source="VOICE")
    print(f"  -> Decision Type: {dec1.decision_type.value}")
    print(f"  -> Execution Route: {dec1.execution_route.value}")
    print(f"  -> Assigned Delegate: {dec1.delegate}")
    print(f"  -> Deterministic Response: '{dec1.deterministic_response}'")
    assert dec1.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec1.delegate in ("TaskScheduler", "SamHarness")
    print(f"  -> PASS (Case 1): Correctly routed to DETERMINISTIC_COMMAND / {dec1.delegate}.")

    # Case 2: "Open Spotify."
    print("\n[Case 2] User utterance: 'Open Spotify.'")
    dec2 = orchestrator.process_turn("Open Spotify.", source="VOICE")
    print(f"  -> Decision Type: {dec2.decision_type.value}")
    print(f"  -> Execution Route: {dec2.execution_route.value}")
    print(f"  -> Assigned Delegate: {dec2.delegate}")
    print(f"  -> Deterministic Response: '{dec2.deterministic_response}'")
    assert dec2.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec2.delegate in ("TaskScheduler", "SamHarness")
    print(f"  -> PASS (Case 2): Correctly routed to DETERMINISTIC_COMMAND / {dec2.delegate}.")

    # Case 3: WhatsApp workflow
    print("\n[Case 3] User utterance: 'Send Rahul a WhatsApp message saying hello'")
    dec3 = orchestrator.process_turn("Send Rahul a WhatsApp message saying hello", source="VOICE")
    print(f"  -> Decision Type: {dec3.decision_type.value}")
    print(f"  -> Execution Route: {dec3.execution_route.value}")
    print(f"  -> Assigned Delegate: {dec3.delegate}")
    print(f"  -> Extracted Plan: {dec3.plan}")
    assert dec3.execution_route == ExecutionRoute.WORKFLOW
    assert dec3.delegate == "ExecutiveAgent"
    assert dec3.plan[0]["contact"] == "Rahul"
    print("  -> PASS (Case 3): Correctly routed to WORKFLOW / ExecutiveAgent.")

    # Case 4: Conversational question
    print("\n[Case 4] User utterance: 'What is the capital of Japan?'")
    dec4 = orchestrator.process_turn("What is the capital of Japan?", source="VOICE")
    print(f"  -> Decision Type: {dec4.decision_type.value}")
    print(f"  -> Execution Route: {dec4.execution_route.value}")
    print(f"  -> Assigned Delegate: {dec4.delegate}")
    print(f"  -> Classification: {dec4.classification}")
    assert dec4.execution_route == ExecutionRoute.CONVERSATION
    assert dec4.delegate == "ConversationManager"
    assert dec4.classification == "CHAT"
    print("  -> PASS (Case 4): Correctly routed to CONVERSATION / ConversationManager.")

    # Case 5: Pending WhatsApp task followed by "Open Spotify."
    print("\n[Case 5] Pending WhatsApp task followed by 'Open Spotify.'")
    pi = PendingInteraction(
        goal_id="goal_wa_runtime_case5",
        original_request="send message on WhatsApp",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)
    print(f"  -> Registered pending task: goal_id={pi.goal_id}, missing_slots={pi.missing_slots}")

    dec5 = orchestrator.process_turn("Open Spotify.", source="VOICE")
    print(f"  -> Decision Type: {dec5.decision_type.value}")
    print(f"  -> Execution Route: {dec5.execution_route.value}")
    print(f"  -> Assigned Delegate: {dec5.delegate}")
    print(f"  -> Target Goal ID: {dec5.target_goal_id}")
    print(f"  -> Filled Slots: {dec5.filled_slots}")
    print(f"  -> Reason: {dec5.reason}")

    assert dec5.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec5.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec5.delegate in ("TaskScheduler", "SamHarness")
    assert dec5.target_goal_id != "goal_wa_runtime_case5"
    assert "contact" not in dec5.filled_slots

    # Check pending task state (either cancelled or unhijacked)
    active = pim.get_active()
    assert active is None or active.goal_id == "goal_wa_runtime_case5"
    print("  -> PASS (Case 5): Pending WhatsApp task did NOT hijack 'Open Spotify'. Routed cleanly to DETERMINISTIC_COMMAND.")

    print("\n" + "=" * 75)
    print("ALL 5 RUNTIME VALIDATION CASES PASSED WITH 100% ACCURACY")
    print("=" * 75)


if __name__ == "__main__":
    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        run_phase3_runtime_validation()
