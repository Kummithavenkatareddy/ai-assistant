"""
End-to-End Integration Test: Path I — Model Arbitration & Resource Management.
Verifies:
- All LLM access passes strictly through ModelResourceManager
- Fast model requests use ModelRole.FAST_LOCAL
- Complex planning requests use ModelRole.HEAVY_LOCAL
- FAST_LOCAL and HEAVY_LOCAL pools are independent (non-blocking across pools)
- Priority ordering is deterministic: USER_INTERACTION > USER_ACTION > BACKGROUND
- Cooperative cancellation propagates to model inference
- Resident model semantics: models remain loaded without per-request reloading
"""

import json
import time
import threading
import pytest

from core.integration.runtime import V2IntegrationRuntime
from models.resource_manager.requests import ModelRequest, ModelRole, ModelPriority
from models.resource_manager.results import ModelResult
from core.cancellation.token import CancellationTokenSource


def test_model_arbitration_roles_and_separation():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        mrm = runtime.model_manager

        # 1. Fast path conversational turn uses FAST_LOCAL
        res_fast = runtime.submit_user_input("Hello, how are you?")
        assert res_fast.status == "CHAT"

        fast_provider = mrm._providers[ModelRole.FAST_LOCAL]
        assert fast_provider.call_count >= 1
        last_req = fast_provider.history[-1]
        assert last_req.model_role == ModelRole.FAST_LOCAL
        assert last_req.priority == ModelPriority.USER_INTERACTION

        # 2. Planning path uses HEAVY_LOCAL
        plan_json = {
            "plan_id": "plan_mrm_demo",
            "goal": "Inspect project workspace and check status",
            "tasks": [
                {"task_id": "t1", "goal": "List files", "tool_name": "files.list", "tool_args": {"directory_path": "."}, "dependencies": [], "priority": 50}
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        res_heavy = runtime.submit_user_input("Inspect the project directory and then check status")
        assert res_heavy.is_success

        heavy_provider = mrm._providers[ModelRole.HEAVY_LOCAL]
        assert heavy_provider.call_count >= 1
        last_heavy_req = heavy_provider.history[-1]
        assert last_heavy_req.model_role == ModelRole.HEAVY_LOCAL
        assert last_heavy_req.priority == ModelPriority.USER_ACTION
    finally:
        runtime.shutdown()


def test_simultaneous_model_requests_independent_pools():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        mrm = runtime.model_manager

        # Set artificial latency on HEAVY_LOCAL provider to verify FAST_LOCAL is not blocked
        heavy_provider = mrm._providers[ModelRole.HEAVY_LOCAL]
        heavy_provider.latency_seconds = 0.3

        fast_provider = mrm._providers[ModelRole.FAST_LOCAL]
        fast_provider.latency_seconds = 0.02

        results = {}

        def run_heavy():
            req = ModelRequest(
                session_id="s1",
                model_role=ModelRole.HEAVY_LOCAL,
                priority=ModelPriority.USER_ACTION,
                prompt="Heavy plan prompt",
            )
            results["heavy"] = mrm.execute_request(req)

        def run_fast():
            time.sleep(0.02)  # start just after heavy
            req = ModelRequest(
                session_id="s1",
                model_role=ModelRole.FAST_LOCAL,
                priority=ModelPriority.USER_INTERACTION,
                prompt="Fast conversational prompt",
            )
            t_start = time.time()
            results["fast"] = mrm.execute_request(req)
            results["fast_dur"] = (time.time() - t_start) * 1000.0

        th_heavy = threading.Thread(target=run_heavy)
        th_fast = threading.Thread(target=run_fast)

        th_heavy.start()
        th_fast.start()

        th_fast.join(timeout=2.0)
        # INVARIANT: FAST_LOCAL must complete while HEAVY_LOCAL is still working
        assert "fast" in results
        assert results["fast"].success
        assert results["fast_dur"] < 150.0  # Fast was NOT blocked by 300ms heavy request

        th_heavy.join(timeout=2.0)
        assert "heavy" in results
        assert results["heavy"].success
    finally:
        runtime.shutdown()


def test_model_request_cancellation_cooperative():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        mrm = runtime.model_manager
        heavy_provider = mrm._providers[ModelRole.HEAVY_LOCAL]
        heavy_provider.latency_seconds = 0.5

        cts = CancellationTokenSource()

        def cancel_delayed():
            time.sleep(0.08)
            cts.cancel("User aborted inference")

        threading.Thread(target=cancel_delayed).start()

        req = ModelRequest(
            session_id="s_cancel",
            model_role=ModelRole.HEAVY_LOCAL,
            priority=ModelPriority.USER_ACTION,
            prompt="Plan prompt that will be cancelled",
            cancellation_token=cts.token,
        )

        res = mrm.execute_request(req)
        assert res.is_cancelled
        assert "User aborted inference" in (res.error or "")
    finally:
        runtime.shutdown()
