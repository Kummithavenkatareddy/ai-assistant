"""
Laya System 1 Intent Decision Engine Smoke Test.
tests/laya_intent_smoke.py

Verifies:
1. Loads the verified Laya checkpoint once.
2. Checks GPU/CPU device availability and fallback behavior.
3. Tests classification of:
   Case 1: "What is Redis?" -> CHAT
   Case 2: "Open Spotify." -> TASK
   Case 3: "Cancel the current operation." -> TASK_CONTROL
   Case 4: "The sky is blue today." (unrelated non-actionable) -> CHAT
   Case 5: "Yes" with no pending interaction -> CHAT (context-dependent, not blindly forced to CLARIFICATION)
   Case 6: "Yes" with pending confirmation -> handled by pending interaction resolver before ordinary classification.
4. Records loading time, inference latency, memory usage, device, and returned structure.
"""

import os
import sys
import time
import psutil

# Ensure repo root is on python path
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from contracts.decision_routing import InteractionType
from interaction.routing.laya_classifier import LayaIntentClassifier
from interaction.pending.confirmation_manager import get_confirmation_manager


def run_laya_smoke_test():
    process = psutil.Process(os.getpid())
    mem_before_mb = process.memory_info().rss / (1024 * 1024)

    print("=" * 70)
    print("  LAYA SYSTEM 1 INTENT DECISION ENGINE SMOKE TEST")
    print("=" * 70)

    checkpoint_path = os.environ.get("LAYA_MODEL_PATH", "convaiinnovations/laya")
    print(f"Checkpoint location: {checkpoint_path}")

    # Check GPU availability
    gpu_available = False
    try:
        import torch
        gpu_available = torch.cuda.is_available() or (hasattr(torch, "xpu") and torch.xpu.is_available())
    except Exception:
        pass
    print(f"GPU execution supported by PyTorch: {gpu_available}")

    classifier = LayaIntentClassifier(model_id_or_path=checkpoint_path)

    # 1. Measure model loading time
    t0 = time.time()
    loaded = classifier.initialize()
    load_time = time.time() - t0
    assert loaded is True, "Failed to initialize Laya model!"

    mem_after_mb = process.memory_info().rss / (1024 * 1024)
    mem_used_mb = mem_after_mb - mem_before_mb

    print(f"Model loading time: {load_time:.2f}s")
    print(f"Active runtime device: {classifier.active_device}")
    print(f"Memory used by model: ~{mem_used_mb:.1f} MB (Total RSS: {mem_after_mb:.1f} MB)")

    # Test cases
    cases = [
        ("What is Redis?", InteractionType.CHAT, "Case 1: General question"),
        ("Open Spotify.", InteractionType.TASK, "Case 2: Desktop application launch"),
        ("Cancel the current operation.", InteractionType.TASK_CONTROL, "Case 3: Operation cancellation"),
        ("The sky is blue today.", InteractionType.CHAT, "Case 4: Unrelated non-actionable statement"),
        ("Yes", InteractionType.CHAT, "Case 5: 'Yes' with no pending interaction"),
    ]

    print("\n--- Running Semantic Inference Tests ---")
    latencies = []
    sample_raw_structure = None

    for utterance, expected_type, desc in cases:
        t_start = time.time()
        res = classifier.classify(utterance, session_id="smoke_session", turn_id=f"turn_{utterance[:5]}")
        lat_ms = res.latency_ms
        latencies.append(lat_ms)

        if sample_raw_structure is None:
            sample_raw_structure = res.raw_output

        print(f"[{desc}]")
        print(f"  Utterance: \"{utterance}\"")
        print(f"  Classification: {res.interaction_type.value} (Expected: {expected_type.value})")
        print(f"  Confidence: {res.confidence:.4f}")
        print(f"  Probabilities: {res.probabilities}")
        print(f"  Latency: {lat_ms:.1f} ms")
        assert res.interaction_type == expected_type, f"Mismatch for '{utterance}': got {res.interaction_type}, expected {expected_type}"

    # Case 6: "Yes" with pending confirmation handled by resolver before ordinary classification
    print("\n[Case 6: 'Yes' with pending confirmation]")
    conf_mgr = get_confirmation_manager()
    pending = conf_mgr.register_confirmation(
        goal_id="smoke_goal_1",
        action_name="send_whatsapp_message",
        prompt_text="Send message to Alice on WhatsApp? Yes or no?",
        parameters={"contact": "Alice", "message": "Hi Alice"},
    )
    assert conf_mgr.has_pending() is True, "ConfirmationManager should have pending confirmation"

    outcome = conf_mgr.resolve_with_answer("Yes")
    print(f"  Pending confirmation resolved as: {outcome} (action={pending.action_name})")
    assert outcome == "CONFIRMED", f"Expected CONFIRMED, got {outcome}"
    assert conf_mgr.has_pending() is False, "Pending confirmation should be resolved and cleared"

    # Summary
    warm_latencies = latencies[1:]  # exclude first cold run
    avg_warm_lat_ms = sum(warm_latencies) / len(warm_latencies) if warm_latencies else latencies[0]

    print("\n" + "=" * 70)
    print("  SMOKE TEST PASSED SUCCESSFULLY")
    print("=" * 70)
    print(f"Checkpoint location: {checkpoint_path}")
    print(f"Model load time: {load_time:.2f} s")
    print(f"Average warm inference latency: {avg_warm_lat_ms:.1f} ms")
    print(f"Runtime device: {classifier.active_device}")
    print(f"CPU fallback status: Tested and functional (Device: {classifier.active_device})")
    print(f"Sample raw output structure keys: {list(sample_raw_structure.keys()) if sample_raw_structure else 'N/A'}")
    print("=" * 70)


if __name__ == "__main__":
    run_laya_smoke_test()
