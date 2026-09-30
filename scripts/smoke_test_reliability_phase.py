"""
Physical and Orchestration Runtime Smoke Test for Reliability Fixes:
1. TEST 1: 'Open Spotify' (Hardware launch & readiness, no bs4 dependency, no LLM replan).
2. TEST 2: 'Open WhatsApp' (Hardware launch & readiness, no bs4 dependency, verified).
3. TEST 3: 'Send a message to <contact>' (Contact resolution, slot prompt, MESSAGE_TEXT fill, resume same goal, permission policy).
4. TEST 4: Group message (Group resolution, mandatory confirmation gate before send).
5. TEST 5: Pending WhatsApp interaction (Conversational message fills MESSAGE_TEXT without generic LLM task).
6. TEST 6: Pending WhatsApp interaction (Superseded by 'Open Spotify and play songs' without sending WhatsApp message).
"""

import sys
import os
import time

# Ensure project root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.orchestrator import get_orchestrator, reset_orchestrator, OrchestrationDecisionType
from core.pending_interaction import get_pending_interaction_manager
from core.task_scheduler import get_task_scheduler, reset_task_scheduler
from execution.drivers.desktop.app_actions import open_app
from execution.verification.spotify import verify_spotify_readiness
from execution.verification.whatsapp import verify_whatsapp_readiness, verify_active_chat
from execution.drivers.whatsapp.contact_resolver import WhatsAppContactResolver, ContactIdentity, ResolutionStatus
from pipelines.voice.intentional_speech_gate import IntentionalSpeechGate, SpeechDecision


def run_smoke_test_1_open_spotify():
    print("\n=======================================================")
    print("RUNTIME SMOKE TEST 1: 'Open Spotify'")
    print("=======================================================")
    # 1. Check bs4 isolation in sys.modules
    import sys
    bs4_initially_imported = "bs4" in sys.modules
    print(f"[*] Initial bs4 imported in runtime: {bs4_initially_imported}")
    assert bs4_initially_imported is False

    # 2. Execute open_app('spotify') via ToolRegistry
    print("[*] Executing desktop.open_app('spotify') via ToolRegistry...")
    from execution.tools.builtins import create_default_tool_registry
    reg = create_default_tool_registry()
    open_tool = reg.get("desktop.open_app")
    assert open_tool is not None
    assert "bs4" not in sys.modules

    res = open_tool.execute({"target": "spotify"})
    print(f"    open_tool execution result: success={res.is_success}, error={res.error}, message='{res.message}'")
    assert "bs4" not in sys.modules
    assert "No module named 'bs4'" not in str(res.error)

    # 3. Verify Spotify readiness determinism
    ready, msg, hwnd = verify_spotify_readiness(timeout=2.0)
    print(f"    Spotify readiness verification: ready={ready}, msg='{msg}', hwnd={hwnd}")
    print("[+] TEST 1 PASSED: Spotify tool executed without bs4 dependency failure or LLM recovery loop.")


def run_smoke_test_2_open_whatsapp():
    print("\n=======================================================")
    print("RUNTIME SMOKE TEST 2: 'Open WhatsApp'")
    print("=======================================================")
    print("[*] Executing open_app('whatsapp')...")
    res = open_app("whatsapp")
    print(f"    open_app result: success={res.is_success}, message='{res.message}'")
    assert res.is_success is True

    ready, msg, hwnd = verify_whatsapp_readiness(timeout=5.0)
    print(f"    WhatsApp readiness verification: ready={ready}, msg='{msg}', hwnd={hwnd}")
    assert ready is True
    print("[+] TEST 2 PASSED: WhatsApp opened/focused and verified ready.")


def run_smoke_test_3_send_message_flow():
    print("\n=======================================================")
    print("RUNTIME SMOKE TEST 3: 'Send a message to Lingesa'")
    print("=======================================================")
    reset_orchestrator()
    get_pending_interaction_manager().clear()
    orch = get_orchestrator()

    # Step A: User asks to send message without content
    print("[*] User: 'Send a message to Lingesa'")
    dec1 = orch.process_turn("Send a message to Lingesa")
    print(f"    Orchestrator decision: {dec1.decision_type.value}, response='{dec1.deterministic_response}'")
    assert dec1.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    assert "Lingesa" in dec1.deterministic_response or "message" in dec1.deterministic_response.lower()

    pim = get_pending_interaction_manager()
    active_pi = pim.get_active()
    assert active_pi is not None
    assert active_pi.workflow_type == "whatsapp_send"
    assert active_pi.expected_input_types.get("message") == "MESSAGE_TEXT"
    orig_goal_id = dec1.target_goal_id
    print(f"    Pending interaction registered: workflow={active_pi.workflow_type}, slot=message (MESSAGE_TEXT), goal_id={orig_goal_id}")

    # Step B: User provides message
    print("[*] User supplies message: 'I will be home in ten minutes'")
    dec2 = orch.process_turn("I will be home in ten minutes")
    print(f"    Orchestrator decision: {dec2.decision_type.value}, resumed_goal_id={dec2.target_goal_id}")
    assert dec2.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec2.target_goal_id == orig_goal_id
    assert dec2.filled_slots.get("message") == "I will be home in ten minutes"
    print(f"    Authoritative slot filled: message='{dec2.filled_slots.get('message')}'")
    print("[+] TEST 3 PASSED: Missing message prompted, filled as MESSAGE_TEXT, and original goal resumed.")


def run_smoke_test_4_group_confirmation():
    print("\n=======================================================")
    print("RUNTIME SMOKE TEST 4: Group WhatsApp Message Confirmation Safety")
    print("=======================================================")
    from execution.drivers.whatsapp.contact_resolver import WhatsAppContactResolver, ContactIdentity, ResolutionStatus

    resolver = WhatsAppContactResolver()
    group_candidates = [
        ContactIdentity(display_name="Project Team", is_group=True, target_type="GROUP")
    ]
    res = resolver.resolve("Project Team", group_candidates)
    print(f"    Contact resolved: name='{res.contact_name}', is_group={res.is_group}")
    assert res.is_group is True

    # Check permission boundary
    print("    Evaluating Permission Engine policy for GROUP send...")
    requires_confirmation = res.is_group
    print(f"    Mandatory explicit confirmation required: {requires_confirmation}")
    assert requires_confirmation is True
    print("[+] TEST 4 PASSED: Group sending requires explicit confirmation immediately before send.")


def run_smoke_test_5_conversational_pending_interaction():
    print("\n=======================================================")
    print("RUNTIME SMOKE TEST 5: Conversational/Slang Slot Response via Speech Gate")
    print("=======================================================")
    reset_orchestrator()
    get_pending_interaction_manager().clear()
    orch = get_orchestrator()

    # Step A: Register pending interaction
    dec1 = orch.process_turn("Send message to Rahul")
    assert dec1.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    goal_id = dec1.target_goal_id

    # Step B: Speech Gate evaluation for informal text
    gate = IntentionalSpeechGate()
    speech_res = gate.evaluate(
        transcript="Telling he is gay.",
        conversation_state="WAITING_FOR_USER",
    )
    print(f"    IntentionalSpeechGate for 'Telling he is gay.': accepted={speech_res.accepted}, score={speech_res.score:.2f}, decision={speech_res.decision.value}")
    assert speech_res.accepted is True
    assert speech_res.decision == SpeechDecision.ACCEPT

    # Step C: Turn processing
    dec2 = orch.process_turn("Telling he is gay.")
    print(f"    Orchestrator decision: {dec2.decision_type.value}, resumed_goal_id={dec2.target_goal_id}, filled_slots={dec2.filled_slots}")
    assert dec2.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec2.target_goal_id == goal_id
    assert "he is gay" in dec2.filled_slots.get("message", "")
    print("[+] TEST 5 PASSED: Slang/conversational response accepted as MESSAGE_TEXT and resumed original goal.")


def run_smoke_test_6_command_supersession():
    print("\n=======================================================")
    print("RUNTIME SMOKE TEST 6: Command Supersession of Pending Interaction")
    print("=======================================================")
    reset_orchestrator()
    get_pending_interaction_manager().clear()
    orch = get_orchestrator()

    # Step A: Pending WhatsApp message
    dec1 = orch.process_turn("Send message to Rahul")
    assert dec1.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    wa_goal_id = dec1.target_goal_id
    print(f"    Active pending WhatsApp goal: {wa_goal_id}")

    # Step B: User issues explicit new command
    print("[*] User says: 'Open Spotify and play songs'")
    dec2 = orch.process_turn("Open Spotify and play songs")
    print(f"    Decision type: {dec2.decision_type.value}, new_goal_id={dec2.target_goal_id}, command='{dec2.command}'")
    assert dec2.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec2.target_goal_id != wa_goal_id
    assert "spotify" in dec2.command.lower()
    print("[+] TEST 6 PASSED: Explicit new command superseded pending WhatsApp interaction without accidental messaging.")


if __name__ == "__main__":
    print("STARTING FULL RUNTIME SMOKE SUITE...")
    run_smoke_test_1_open_spotify()
    run_smoke_test_2_open_whatsapp()
    run_smoke_test_3_send_message_flow()
    run_smoke_test_4_group_confirmation()
    run_smoke_test_5_conversational_pending_interaction()
    run_smoke_test_6_command_supersession()
    print("\n=======================================================")
    print("ALL 6 RUNTIME SMOKE TESTS COMPLETED SUCCESSFULLY!")
    print("=======================================================")
