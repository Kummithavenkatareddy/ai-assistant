"""
Controlled Runtime Validation Script for Phase 2: Task Ownership & Continuation.

Steps validated:
1. Start Sam components (Orchestrator, UnifiedInputPipeline, PendingInteractionManager).
2. Create a WhatsApp interaction that waits for a slot (e.g. contact name).
3. Process an unrelated command: "Open Spotify".
4. Verify that the WhatsApp task does NOT consume "Open Spotify" as a slot.
5. Verify that "Open Spotify" follows normal orchestration (dispatched as NEW_TASK open_app).
6. Verify that the old task's lifecycle is correctly preserved/represented without corruption.
7. Process a legitimate follow-up: "Rahul" and verify completion.
"""

import os
import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import time
from unittest.mock import MagicMock, patch

from core.orchestrator import get_orchestrator, OrchestrationDecisionType
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.unified_input_pipeline import UnifiedInputPipeline


def run_runtime_validation():
    print("=" * 70)
    print("PHASE 2 CONTROLLED RUNTIME VALIDATION: TASK OWNERSHIP & CONTINUATION")
    print("=" * 70)

    # 1. Initialize Components
    print("\n[Step 1] Initializing Orchestration & Input Pipeline components...")
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()
    pim.clear()
    pipeline = UnifiedInputPipeline()
    print("  -> Central Orchestrator, UnifiedInputPipeline & PendingInteractionManager ready.")

    # 2. Create WhatsApp interaction waiting for a slot
    print("\n[Step 2] Creating WhatsApp interaction waiting for contact slot...")
    pi = PendingInteraction(
        goal_id="goal_wa_runtime_test",
        original_request="send a message on WhatsApp",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)
    active = pim.get_active()
    print(f"  -> Pending interaction registered: goal_id={active.goal_id}, missing_slots={active.missing_slots}")
    print(f"  -> Prompt displayed to user: '{active.question}'")

    # 3. Process unrelated command "Open Spotify"
    print("\n[Step 3] Incoming user utterance: 'Open Spotify'...")
    decision = orchestrator.process_turn("Open Spotify", source="VOICE")

    print(f"  -> Orchestration Decision Type: {decision.decision_type.value}")
    print(f"  -> Decision Intent Type: {decision.intent_type}")
    print(f"  -> Target Goal ID: {decision.target_goal_id}")
    print(f"  -> Filled Slots: {decision.filled_slots}")
    print(f"  -> Decision Reason: {decision.reason}")

    # 4. Verification: Did WhatsApp consume "Open Spotify"?
    print("\n[Step 4] Verifying WhatsApp task did NOT consume 'Open Spotify' as slot...")
    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK, "Expected NEW_TASK decision"
    assert "contact" not in decision.filled_slots, "Error: 'Open Spotify' was captured as contact slot!"
    print("  -> PASS: 'Open Spotify' was NOT consumed by the pending WhatsApp task.")

    # 5. Verification: Followed normal orchestration
    print("\n[Step 5] Verifying 'Open Spotify' followed normal deterministic orchestration...")
    assert decision.intent_type == "open_app", "Expected open_app intent"
    assert decision.deterministic_response == "Spotify opened." or decision.plan[0]["app_name"] == "spotify"
    print("  -> PASS: 'Open Spotify' correctly resolved to deterministic open_app plan.")

    # 6. Verification: Lifecycle of old task
    print("\n[Step 6] Verifying pending task lifecycle remains intact & waiting...")
    active_after = pim.get_active()
    assert active_after is not None and active_after.goal_id == "goal_wa_runtime_test"
    print(f"  -> PASS: Pending interaction goal_id={active_after.goal_id} remains active and uncorrupted.")

    # 7. Complete pending interaction with genuine follow-up
    print("\n[Step 7] Incoming legitimate slot fill utterance: 'Rahul'...")
    cont_decision = orchestrator.process_turn("Rahul", source="VOICE")
    print(f"  -> Orchestration Decision Type: {cont_decision.decision_type.value}")
    print(f"  -> Target Goal ID: {cont_decision.target_goal_id}")
    print(f"  -> Filled Slots: {cont_decision.filled_slots}")
    print(f"  -> Decision Reason: {cont_decision.reason}")

    assert cont_decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert cont_decision.target_goal_id == "goal_wa_runtime_test"
    assert cont_decision.filled_slots.get("contact") == "Rahul"
    print("  -> PASS: 'Rahul' successfully and cleanly resumed the WhatsApp interaction.")

    print("\n" + "=" * 70)
    print("CONTROLLED RUNTIME VALIDATION PASSED SUCCESSFULLY (7/7 VERIFICATIONS)")
    print("=" * 70)


if __name__ == "__main__":
    # Mock assistant.speech to avoid TTS initialization delay during script
    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        run_runtime_validation()
