"""
Offline Laya Smoke Test
Section 28 of Architectural Specification.

Verifies:
1. Loads the cklxx/laya-browser checkpoint.
2. Creates a small synthetic browser state with 3-5 candidate elements.
3. Asks Laya to select operation and target.
4. Prints provider, model/checkpoint, selected operation, selected target, confidence, latency.
"""

import time
import os
import sys

def run_laya_smoke():
    checkpoint_dir = os.environ.get(
        "LAYA_MODEL_PATH",
        r"C:\Users\kvred\projects\ai-assistant\models\cache\laya\laya-browser",
    )

    print(f"=== OFFLINE LAYA SMOKE TEST ===")
    print(f"Provider: LayaDecisionProvider (local transformer inference)")
    print(f"Model/Checkpoint: {checkpoint_dir}")

    t0 = time.time()
    from transformers import AutoModel
    model = AutoModel.from_pretrained(checkpoint_dir, trust_remote_code=True)
    load_latency_s = time.time() - t0
    print(f"Load latency: {load_latency_s:.2f}s")

    synthetic_state = {
        "url": "https://www.local-travel.test/buses",
        "title": "Bus Booking Portal",
        "text": "Book intercity bus tickets across India. Enter origin and destination.",
        "actions": [
            {"id": "obs_1_e1", "kind": "fill", "node": 1, "label": "From City", "role": "searchbox", "value": ""},
            {"id": "obs_1_e2", "kind": "fill", "node": 2, "label": "To City", "role": "searchbox", "value": ""},
            {"id": "obs_1_e3", "kind": "fill", "node": 3, "label": "Date of Journey", "role": "textbox", "value": ""},
            {"id": "obs_1_e4", "kind": "click", "node": 4, "label": "Search Buses", "role": "button"},
        ],
    }

    goal = "Search buses from Nellore to Bangalore on 2026-10-10"

    t1 = time.time()
    decision = model.decide(synthetic_state, goal=goal, history=[])
    inference_latency_ms = (time.time() - t1) * 1000

    selected_op = decision.get("operation")
    selected_target = decision.get("action", {}).get("id")
    confidence = decision.get("confidence", 0.0)

    print(f"Selected Operation: {selected_op}")
    print(f"Selected Target: {selected_target}")
    print(f"Confidence/Probabilities: {confidence:.4f}")
    print(f"Inference Latency: {inference_latency_ms:.1f}ms")
    print(f"=== SMOKE TEST COMPLETED SUCCESSFULLY ===")

    assert selected_op in ("TYPE_TEXT", "CLICK", "FILL", "SELECT"), f"Unexpected op: {selected_op}"
    assert selected_target in ("obs_1_e1", "obs_1_e2", "obs_1_e3", "obs_1_e4"), f"Unexpected target: {selected_target}"
    assert confidence > 0.0, "Confidence must be > 0"
    return decision

if __name__ == "__main__":
    run_laya_smoke()
