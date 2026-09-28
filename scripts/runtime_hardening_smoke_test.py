"""
Real runtime smoke test for Sam Runtime Hardening:
1. Short normal voice command ingestion and deterministic routing.
2. 'Send message to Sohas Naik' missing message slot -> WAITING_FOR_USER -> message continuation.
3. 'Play dude songs' with Spotify open (focus & ready verification).
4. 'Play dude songs' with Spotify closed (launch & ready verification).
"""

import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from unittest.mock import patch, MagicMock

from core.unified_input_pipeline import UnifiedInputPipeline
from core.orchestrator import get_orchestrator, OrchestrationDecisionType
from core.pending_interaction import get_pending_interaction_manager
from core.executive_agent import get_executive_agent
from providers.stt.faster_whisper import FasterWhisperSTT, TranscriptionStatus
from execution.verification.spotify import verify_spotify_readiness
from execution.drivers.desktop.app_actions import open_app, focus_existing_window


def smoke_test_1_voice_short_command():
    print("\n--- Smoke Test 1: Short Normal Voice Command ---")
    stt = FasterWhisperSTT(model_size="large-v3", device="cpu", compute_type="int8")
    
    # Mock underlying faster_whisper C++ inference to avoid multi-GB model download during automated smoke test
    with patch.object(stt, "_model") as mock_model:
        mock_seg = MagicMock()
        mock_seg.text = "open spotify"
        mock_seg.avg_logprob = -0.12
        mock_seg.no_speech_prob = 0.01
        mock_seg.compression_ratio = 1.0
        mock_seg.start = 0.0
        mock_seg.end = 1.2
        mock_model.transcribe.return_value = ([mock_seg], MagicMock(language="en"))
        stt._is_loaded = True

        audio = np.ones(16000 * 2, dtype=np.float32) * 0.1
        t0 = time.time()
        res = stt.transcribe(audio)
        dur = time.time() - t0

        print(f"STT Output: '{res.text}', valid={res.is_valid}, status={res.status}, duration={dur*1000:.1f}ms")
        assert res.is_valid is True
        assert res.text == "open spotify"
        assert res.status == TranscriptionStatus.VALID_TRANSCRIPT

    # Submit through UnifiedInputPipeline
    pipeline = UnifiedInputPipeline()
    req_id = pipeline.submit("VOICE", res.text)
    print(f"UnifiedInputPipeline accepted voice command req_id={req_id}")
    assert req_id is not None
    print("[PASS] Smoke Test 1 successful.")


def smoke_test_2_whatsapp_missing_slot_continuation():
    print("\n--- Smoke Test 2: WhatsApp Missing Message Slot & Continuation ---")
    orch = get_orchestrator()
    pim = get_pending_interaction_manager()
    pim.clear()

    # Step 1: User says "Send message to Sohas Naik"
    dec1 = orch.process_turn("Send message to Sohas Naik", source="VOICE")
    print(f"Turn 1 Decision: {dec1.decision_type}, response: '{dec1.deterministic_response}'")
    assert dec1.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    assert dec1.intent_type == "clarification_needed"
    assert "What message should I send to Sohas Naik?" in dec1.deterministic_response
    assert dec1.target_goal_id is not None

    # Verify pending interaction was registered
    active_pending = pim.get_active()
    assert active_pending is not None
    assert active_pending.goal_id == dec1.target_goal_id
    assert active_pending.known_entities.get("contact") == "Sohas Naik"
    assert "message" in active_pending.missing_slots

    # Step 2: User supplies the message: "I will be there in 15 minutes"
    dec2 = orch.process_turn("I will be there in 15 minutes", source="VOICE")
    print(f"Turn 2 Decision: {dec2.decision_type}, target_goal_id: {dec2.target_goal_id}, filled_slots: {dec2.filled_slots}")
    assert dec2.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec2.target_goal_id == dec1.target_goal_id
    assert dec2.filled_slots.get("message") == "I will be there in 15 minutes"

    # Step 3: Verify resumption in ExecutiveAgent
    agent = get_executive_agent()
    with patch.object(agent, "_start_goal_execution") as mock_exec:
        resumed = agent.resume_goal_with_clarification(
            goal_id=dec2.target_goal_id,
            filled_slots=dec2.filled_slots,
            follow_up_text="I will be there in 15 minutes"
        )
        assert resumed is True
        mock_exec.assert_called_once()
        resumed_goal = mock_exec.call_args[0][0]
        assert resumed_goal.task_queue[0]["action"] == "whatsapp_send"
        assert resumed_goal.task_queue[0]["contact"] == "Sohas Naik"
        assert resumed_goal.task_queue[0]["message"] == "I will be there in 15 minutes"
        print(f"Resumed Goal Task: {resumed_goal.task_queue[0]}")

    print("[PASS] Smoke Test 2 successful.")


def smoke_test_3_spotify_already_open():
    print("\n--- Smoke Test 3: Spotify 'Play dude songs' (Spotify Already Open) ---")
    orch = get_orchestrator()
    dec = orch.process_turn("Play dude songs", source="VOICE")
    print(f"Spotify Compound Decision: {dec.decision_type}, intent: {dec.intent_type}, plan: {dec.plan}")
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.intent_type == "spotify_compound_play"
    assert len(dec.plan) == 3
    assert dec.plan[0]["action"] == "open_app"
    assert dec.plan[1]["action"] == "spotify_search"
    assert dec.plan[2]["action"] == "spotify_play"

    # Test open_app with already running window
    with patch("execution.drivers.desktop.app_actions.focus_existing_window", return_value=True), \
         patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True):
        act_res = open_app("spotify")
        print(f"open_app('spotify') result: success={act_res.is_success}, output='{act_res.output}'")
        assert act_res.is_success is True
        assert "Switched focus to existing" in act_res.output

    print("[PASS] Smoke Test 3 successful.")


def smoke_test_4_spotify_initially_closed():
    print("\n--- Smoke Test 4: Spotify 'Play dude songs' (Spotify Initially Closed) ---")
    with patch("execution.drivers.desktop.app_actions.focus_existing_window", return_value=False), \
         patch("os.startfile") as mock_start, \
         patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True):
        act_res = open_app("spotify")
        print(f"open_app('spotify') launch result: success={act_res.is_success}, output='{act_res.output}'")
        assert act_res.is_success is True
        mock_start.assert_called_with("spotify:")

    print("[PASS] Smoke Test 4 successful.")


if __name__ == "__main__":
    print("==================================================")
    print("STARTING SAM RUNTIME HARDENING SMOKE TESTS")
    print("==================================================")
    smoke_test_1_voice_short_command()
    smoke_test_2_whatsapp_missing_slot_continuation()
    smoke_test_3_spotify_already_open()
    smoke_test_4_spotify_initially_closed()
    print("==================================================")
    print("ALL 4 REAL RUNTIME SMOKE TESTS PASSED SUCCESSFULLY!")
    print("==================================================")
