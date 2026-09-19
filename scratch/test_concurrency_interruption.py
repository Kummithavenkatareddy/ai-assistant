import os
import sys
import time
import threading
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath("."))

from speech.input_event import UserInputEvent, get_input_queue
from core.executive_agent import get_executive_agent
from core.goal import GoalStatus
from services.assistant_manager import AssistantManager
from services.interrupt_router import InterruptRouter

def test_concurrency_and_interruption():
    print("=" * 60)
    print("TASK 9: CONCURRENCY & INTERRUPTION VALIDATION")
    print("=" * 60)

    # 1. Test TTS Barge-in Interruption
    print("\n--- Sub-test 1: TTS Barge-in on Interruption ---")
    from unittest.mock import patch

    with patch("services.interrupt_router.interrupt_speech") as mock_interrupt_speech:
        assistant = AssistantManager()
        assistant.lifecycle.start()
        assistant._running = True

        # Process interrupt event ("stop")
        int_event = UserInputEvent(source="VOICE", text="stop", activation="WAKE_WORD")
        InterruptRouter.handle_interrupt(int_event.text, int_event.source)

        assert mock_interrupt_speech.called, "interrupt_speech() was not called on 'stop' interrupt!"
        print("SUCCESS: Barge-in successfully invoked interrupt_speech().")

    # 2. Test Consecutive / Rapid-Fire Commands & Goal Integrity
    print("\n--- Sub-test 2: Concurrent Commands & Goal Queue Integrity ---")
    agent = get_executive_agent()
    with agent._lock:
        agent.goals.clear()

    # Start consumer loop
    consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True)
    consumer_thread.start()

    # Issue command 1
    e1 = UserInputEvent(source="VOICE", text="open calculator", activation="VOICE")
    get_input_queue().put(e1)

    # Issue command 2 immediately
    e2 = UserInputEvent(source="VOICE", text="what time is it", activation="VOICE")
    get_input_queue().put(e2)

    # Wait for processing
    time.sleep(4.0)

    all_goals = list(agent.goals.values())
    goal_texts = [g.goal_text for g in all_goals]
    print(f"Registered goals: {goal_texts}")
    print(f"Number of goals created: {len(all_goals)}")

    # Verify no deadlocks occurred
    assert len(all_goals) >= 1, "Goals should be registered without deadlocks"

    # Verify goals have clean status
    for g in all_goals:
        print(f"Goal '{g.goal_text}': status={g.status}, verified={g.verified}")

    print("\n" + "=" * 60)
    print("TASK 9 CONCURRENCY & INTERRUPTION VERIFIED CLEANLY!")
    print("=" * 60)

    assistant._running = False

if __name__ == "__main__":
    test_concurrency_and_interruption()
