import os
import sys

sys.path.insert(0, os.path.abspath("."))

import time
import threading
from unittest.mock import MagicMock, patch
from speech.input_event import UserInputEvent, get_input_queue
from core.confirmation_manager import get_confirmation_manager
from core.executive_agent import get_executive_agent
from core.goal import GoalStatus
from services.assistant_manager import AssistantManager

def main():
    print("=" * 60)
    print("TASK 8: REAL VOICE PIPELINE & CONFIRMATION FLOW VERIFICATION")
    print("=" * 60)

    conf_mgr = get_confirmation_manager()
    conf_mgr.clear("task8_test")
    agent = get_executive_agent()
    with agent._lock:
        agent.goals.clear()

    # Track spoken messages from Buddy
    spoken_messages = []
    def mock_speak(text, completed_event=None):
        if text:
            spoken_messages.append(text)
            print(f"[BUDDY TTS] Spoke: {text!r}")
        if completed_event and hasattr(completed_event, "set"):
            completed_event.set()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak
    mock_speech.listen_quick.return_value = ""  # Voice quick-listen timeout
    mock_speech.is_speaking_or_queued.return_value = False

    assistant = AssistantManager()
    assistant.speech = mock_speech
    assistant.executor.speech = mock_speech
    assistant.lifecycle.start()
    assistant._running = True

    # Start consumer loop in background
    consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True, name="Task8ConsumerThread")
    consumer_thread.start()

    # Part 1: Voice command "Open Notepad"
    print("\n--- Part 1: Voice Command 'Open Notepad' ---")
    spoken_messages.clear()
    event_cmd1 = UserInputEvent(source="VOICE", text="Open Notepad", activation="VOICE")
    get_input_queue().put(event_cmd1)

    time.sleep(3.0)
    print(f"Part 1 Spoken responses: {spoken_messages}")

    # Part 2: WhatsApp Voice Flow
    print("\n--- Part 2: WhatsApp Command & Confirmation Flow ---")
    spoken_messages.clear()
    cmd2 = "Send Rahul a WhatsApp message saying I'll be home in 10 minutes."
    event_cmd2 = UserInputEvent(source="VOICE", text=cmd2, activation="VOICE")
    get_input_queue().put(event_cmd2)

    # Wait for confirmation to be registered
    start = time.time()
    while time.time() - start < 15.0:
        if conf_mgr.has_pending():
            break
        time.sleep(0.1)

    assert conf_mgr.has_pending(), "ConfirmationManager must have pending confirmation registered"
    pending = conf_mgr.get_pending()
    orig_goal_id = pending.goal_id
    print(f"Pending confirmation registered: ID={pending.confirmation_id} | Goal ID={orig_goal_id[:8]} | Action={pending.action_name}")
    print(f"Prompt text: {pending.prompt_text!r}")

    # Check goal in ExecutiveAgent
    orig_goal = agent.goals.get(orig_goal_id)
    assert orig_goal is not None, "Original goal must exist in ExecutiveAgent"
    print(f"Original goal status before confirmation: {orig_goal.status}")

    # Part 3: User says "yes" via VOICE
    print("\n--- Part 3: User responds 'yes' via VOICE ---")
    event_yes = UserInputEvent(source="VOICE", text="yes", activation="VOICE")
    get_input_queue().put(event_yes)

    # Wait for resumption and completion/failure
    start = time.time()
    while time.time() - start < 15.0:
        with orig_goal.lock:
            if orig_goal.status in ("COMPLETED", "FAILED", GoalStatus.COMPLETED, GoalStatus.FAILED):
                break
        time.sleep(0.1)

    print(f"Original goal final status: {orig_goal.status}")
    print(f"Original goal verified state: {orig_goal.verified}")
    print(f"Original goal execution results: {orig_goal.execution_results}")

    # Verify no duplicate goal named "yes" was created
    all_goals = list(agent.goals.values())
    goal_texts = [g.goal_text for g in all_goals]
    print(f"All goals in ExecutiveAgent: {goal_texts}")
    assert "yes" not in goal_texts, "ERROR: Duplicate goal 'yes' was created!"

    # Verify Buddy's speech behavior: did Buddy falsely claim success?
    print(f"\nAll Spoken Responses during flow: {spoken_messages}")
    false_claims = [m for m in spoken_messages if "sent" in m.lower() or "delivered" in m.lower()]
    print(f"False completion announcements detected: {false_claims}")
    assert len(false_claims) == 0, f"ERROR: Buddy made a false completion announcement: {false_claims}"

    print("\n" + "=" * 60)
    print("TASK 8 VERIFICATION PASSED CLEANLY!")
    print("=" * 60)

    assistant._running = False

if __name__ == "__main__":
    main()
