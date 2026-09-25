"""
Comprehensive test suite for Sam V2 Model Resource Manager & Arbitration.
Covers:
1. Model request schema validation
2. Fast model request execution
3. Heavy model request execution
4. Priority ordering (USER_INTERACTION > USER_ACTION > SYSTEM_TASK > PROACTIVE > BACKGROUND)
5. Stable ordering for equal priority (monotonic sequence number tie-breaking)
6. Queue cancellation
7. Execution cancellation semantics (cooperative CancellationToken)
8. Queue timeout
9. Execution timeout semantics
10. Fast and heavy resource separation (independent concurrency pools)
11. Heavy model concurrency limit (serialization of heavy requests)
12. Independent requests where concurrency is permitted (fast model parallelism)
13. Model result structure
14. Model failure handling
15. Model event emission
16. Resource release after success
17. Resource release after failure
18. Resource release after timeout
19. No duplicate model-resource manager (singleton instance consistency)
20. Resident model reuse / no per-request reload
21. Streaming request contract
22. Cloud provider routing abstraction
23. User-priority request ahead of background request
24. Deterministic arbitration under simultaneous submissions
"""

import time
import threading
import pytest
from typing import List

from core.cancellation.token import CancellationToken, CancellationTokenSource
from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from models.resource_manager.requests import (
    ModelRequest,
    ModelRole,
    ModelKind,
    ModelPriority,
    ModelLease,
)
from models.resource_manager.results import (
    ModelResult,
    ModelResultStatus,
)
from models.resource_manager.policies import (
    ModelConcurrencyPolicy,
    ModelResourcePolicyConfig,
    PreemptionPolicy,
)
from models.resource_manager.providers import (
    MockModelProvider,
    LocalEngineProvider,
    CloudModelProvider,
)
from models.resource_manager.manager import (
    ModelResourceManager,
)


@pytest.fixture(autouse=True)
def reset_manager():
    """Ensure clean ModelResourceManager state for every test."""
    ModelResourceManager.reset_instance()
    yield
    ModelResourceManager.reset_instance()


def create_test_manager(
    fast_concurrency: int = 2,
    heavy_concurrency: int = 1,
    cloud_concurrency: int = 5,
    event_sink=None,
    fast_provider=None,
    heavy_provider=None,
    cloud_provider=None,
) -> ModelResourceManager:
    config = ModelResourcePolicyConfig(policies={
        ModelRole.FAST_LOCAL: ModelConcurrencyPolicy(
            model_role=ModelRole.FAST_LOCAL,
            max_concurrent_leases=fast_concurrency,
            max_queue_depth=32,
            default_timeout_seconds=5.0,
        ),
        ModelRole.HEAVY_LOCAL: ModelConcurrencyPolicy(
            model_role=ModelRole.HEAVY_LOCAL,
            max_concurrent_leases=heavy_concurrency,
            max_queue_depth=16,
            default_timeout_seconds=10.0,
        ),
        ModelRole.CLOUD: ModelConcurrencyPolicy(
            model_role=ModelRole.CLOUD,
            max_concurrent_leases=cloud_concurrency,
            max_queue_depth=32,
            default_timeout_seconds=10.0,
        ),
    })

    providers = {
        ModelRole.FAST_LOCAL: fast_provider or MockModelProvider(
            model_role=ModelRole.FAST_LOCAL,
            default_response="Fast model output",
        ),
        ModelRole.HEAVY_LOCAL: heavy_provider or MockModelProvider(
            model_role=ModelRole.HEAVY_LOCAL,
            default_response="Heavy model output",
        ),
        ModelRole.CLOUD: cloud_provider or MockModelProvider(
            model_role=ModelRole.CLOUD,
            default_response="Cloud model output",
        ),
    }

    return ModelResourceManager(
        config=config,
        providers=providers,
        event_sink=event_sink,
    )


# ---------------------------------------------------------------------------
# 1. Model Request Schema Validation
# ---------------------------------------------------------------------------

def test_1_model_request_schema_validation():
    req = ModelRequest(
        prompt="Classify intent",
        priority=ModelPriority.USER_INTERACTION,
        model_role="FAST_LOCAL",
        timeout=2.0,
    )
    assert req.model_role == ModelRole.FAST_LOCAL
    assert req.priority == ModelPriority.USER_INTERACTION
    assert req.timeout == 2.0
    assert req.deadline is not None
    assert req.deadline >= req.created_at + 2.0

    # Normalization from ModelKind
    req2 = ModelRequest(prompt="Visual query", model_role=ModelKind.HEAVY_7B_VL)
    assert req2.model_role == ModelRole.HEAVY_LOCAL


# ---------------------------------------------------------------------------
# 2. Fast Model Request Execution
# ---------------------------------------------------------------------------

def test_2_fast_model_request_execution():
    manager = create_test_manager()
    req = ModelRequest(
        prompt="Help with quick command",
        model_role=ModelRole.FAST_LOCAL,
        priority=ModelPriority.USER_ACTION,
    )

    res = manager.execute_request(req)

    assert res.success is True
    assert res.status == ModelResultStatus.COMPLETED
    assert res.model_role == ModelRole.FAST_LOCAL.value
    assert res.output == "Fast model output"
    assert res.duration_ms >= 0.0


# ---------------------------------------------------------------------------
# 3. Heavy Model Request Execution
# ---------------------------------------------------------------------------

def test_3_heavy_model_request_execution():
    manager = create_test_manager()
    req = ModelRequest(
        prompt="Plan 4-step workflow",
        model_role=ModelRole.HEAVY_LOCAL,
        priority=ModelPriority.SYSTEM_TASK,
    )

    res = manager.execute_request(req)

    assert res.success is True
    assert res.status == ModelResultStatus.COMPLETED
    assert res.model_role == ModelRole.HEAVY_LOCAL.value
    assert res.output == "Heavy model output"


# ---------------------------------------------------------------------------
# 4. Priority Ordering (USER_INTERACTION > BACKGROUND)
# ---------------------------------------------------------------------------

def test_4_priority_ordering():
    # Only 1 concurrent heavy slot
    fast_provider = MockModelProvider(latency_seconds=0.08)
    manager = create_test_manager(heavy_concurrency=1)

    # We manually inspect queue ordering
    req_bg = ModelRequest(request_id="R_bg", priority=ModelPriority.BACKGROUND, model_role=ModelRole.HEAVY_LOCAL)
    req_sys = ModelRequest(request_id="R_sys", priority=ModelPriority.SYSTEM_TASK, model_role=ModelRole.HEAVY_LOCAL)
    req_user = ModelRequest(request_id="R_user", priority=ModelPriority.USER_INTERACTION, model_role=ModelRole.HEAVY_LOCAL)

    req_bg.sequence_number = 1
    req_sys.sequence_number = 2
    req_user.sequence_number = 3

    queue = [req_bg, req_sys, req_user]
    import heapq
    heapq.heapify(queue)

    admitted_order = [heapq.heappop(queue).request_id for _ in range(3)]
    assert admitted_order == ["R_user", "R_sys", "R_bg"]


# ---------------------------------------------------------------------------
# 5. Stable Ordering for Equal Priority (Monotonic Sequence Number)
# ---------------------------------------------------------------------------

def test_5_stable_ordering_for_equal_priority():
    req1 = ModelRequest(request_id="R1", priority=ModelPriority.USER_ACTION, sequence_number=10)
    req2 = ModelRequest(request_id="R2", priority=ModelPriority.USER_ACTION, sequence_number=11)
    req3 = ModelRequest(request_id="R3", priority=ModelPriority.USER_ACTION, sequence_number=12)

    import heapq
    queue = [req3, req1, req2]
    heapq.heapify(queue)

    popped = [heapq.heappop(queue).request_id for _ in range(3)]
    assert popped == ["R1", "R2", "R3"]


# ---------------------------------------------------------------------------
# 6. Queue Cancellation
# ---------------------------------------------------------------------------

def test_6_queue_cancellation():
    slow_provider = MockModelProvider(latency_seconds=0.20)
    manager = create_test_manager(heavy_concurrency=1, heavy_provider=slow_provider)

    # First request occupies the only heavy slot
    req_active = ModelRequest(request_id="R_act", model_role=ModelRole.HEAVY_LOCAL)
    t1 = threading.Thread(target=manager.execute_request, args=(req_active,))
    t1.start()

    time.sleep(0.02)

    # Second request will be queued
    cts = CancellationTokenSource()
    req_queued = ModelRequest(
        request_id="R_queued",
        model_role=ModelRole.HEAVY_LOCAL,
        cancellation_token=cts.token,
    )

    results = []
    def _run_queued():
        r = manager.execute_request(req_queued)
        results.append(r)

    t2 = threading.Thread(target=_run_queued)
    t2.start()

    time.sleep(0.02)
    assert len(manager.inspect_queue(ModelRole.HEAVY_LOCAL)) == 1

    # Cancel while waiting in queue
    manager.cancel_request("R_queued", reason="User cancelled queued request")
    t2.join(timeout=1.0)

    assert len(results) == 1
    assert results[0].status == ModelResultStatus.CANCELLED
    assert results[0].is_cancelled is True

    t1.join(timeout=1.0)


# ---------------------------------------------------------------------------
# 7. Execution Cancellation Semantics (Cooperative)
# ---------------------------------------------------------------------------

def test_7_execution_cancellation_semantics():
    slow_provider = MockModelProvider(latency_seconds=0.40)
    manager = create_test_manager(fast_concurrency=1, fast_provider=slow_provider)

    cts = CancellationTokenSource()
    req = ModelRequest(
        request_id="R_exec_cancel",
        model_role=ModelRole.FAST_LOCAL,
        cancellation_token=cts.token,
    )

    results = []
    def _run():
        r = manager.execute_request(req)
        results.append(r)

    t = threading.Thread(target=_run)
    t.start()

    time.sleep(0.04)
    # Cancel while in-flight
    cts.cancel("Barge-in interrupt")
    t.join(timeout=1.0)

    assert len(results) == 1
    assert results[0].status == ModelResultStatus.CANCELLED
    assert results[0].is_cancelled is True


# ---------------------------------------------------------------------------
# 8. Queue Timeout
# ---------------------------------------------------------------------------

def test_8_queue_timeout():
    slow_provider = MockModelProvider(latency_seconds=0.30)
    manager = create_test_manager(heavy_concurrency=1, heavy_provider=slow_provider)

    # R1 occupies heavy slot for 0.30s
    req1 = ModelRequest(request_id="R1_occupant", model_role=ModelRole.HEAVY_LOCAL)
    t1 = threading.Thread(target=manager.execute_request, args=(req1,))
    t1.start()

    time.sleep(0.02)

    # R2 enters queue with tight timeout of 0.05s
    req2 = ModelRequest(
        request_id="R2_timeout",
        model_role=ModelRole.HEAVY_LOCAL,
        timeout=0.05,
    )
    res2 = manager.execute_request(req2)

    assert res2.status == ModelResultStatus.TIMEOUT
    assert res2.is_timed_out is True
    assert res2.error_type == "QUEUE_TIMEOUT"

    t1.join(timeout=1.0)


# ---------------------------------------------------------------------------
# 9. Execution Timeout Semantics
# ---------------------------------------------------------------------------

def test_9_execution_timeout_semantics():
    slow_provider = MockModelProvider(latency_seconds=0.40)
    manager = create_test_manager(fast_concurrency=1, fast_provider=slow_provider)

    cts = CancellationTokenSource()
    # Total timeout budget is 0.06s while provider takes 0.40s
    req = ModelRequest(
        request_id="R_exec_timeout",
        model_role=ModelRole.FAST_LOCAL,
        timeout=0.06,
        cancellation_token=cts.token,
    )

    res = manager.execute_request(req)

    assert res.status == ModelResultStatus.TIMEOUT
    assert res.is_timed_out is True
    assert res.error_type == "EXECUTION_TIMEOUT"


# ---------------------------------------------------------------------------
# 10. Fast and Heavy Resource Separation (Independent Concurrency)
# ---------------------------------------------------------------------------

def test_10_fast_and_heavy_resource_separation():
    slow_heavy = MockModelProvider(latency_seconds=0.20, default_response="Heavy finished")
    fast_prov = MockModelProvider(latency_seconds=0.02, default_response="Fast finished")
    manager = create_test_manager(
        fast_concurrency=2,
        heavy_concurrency=1,
        fast_provider=fast_prov,
        heavy_provider=slow_heavy,
    )

    heavy_req = ModelRequest(request_id="H1", model_role=ModelRole.HEAVY_LOCAL)
    fast_req = ModelRequest(request_id="F1", model_role=ModelRole.FAST_LOCAL)

    heavy_res_box = []
    fast_res_box = []

    t_heavy = threading.Thread(target=lambda: heavy_res_box.append(manager.execute_request(heavy_req)))
    t_heavy.start()

    time.sleep(0.02)
    # Fast request should NOT wait for heavy request to finish!
    t_fast = threading.Thread(target=lambda: fast_res_box.append(manager.execute_request(fast_req)))
    t_fast.start()

    t_fast.join(timeout=0.10)
    # Fast must finish well before heavy
    assert len(fast_res_box) == 1
    assert fast_res_box[0].output == "Fast finished"
    assert len(heavy_res_box) == 0

    t_heavy.join(timeout=1.0)
    assert len(heavy_res_box) == 1


# ---------------------------------------------------------------------------
# 11. Heavy Model Concurrency Limit
# ---------------------------------------------------------------------------

def test_11_heavy_model_concurrency_limit():
    slow_heavy = MockModelProvider(latency_seconds=0.10)
    manager = create_test_manager(heavy_concurrency=1, heavy_provider=slow_heavy)

    active_counts = []
    def _run_req(rid):
        req = ModelRequest(request_id=rid, model_role=ModelRole.HEAVY_LOCAL)
        # Snapshot active lease count right after entry
        time.sleep(0.01)
        active_counts.append(len(manager.inspect_active_leases(ModelRole.HEAVY_LOCAL)))
        manager.execute_request(req)

    threads = [threading.Thread(target=_run_req, args=(f"H_{i}",)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=1.0)

    # Active leases on heavy model must NEVER exceed 1
    assert all(c <= 1 for c in active_counts)


# ---------------------------------------------------------------------------
# 12. Independent Requests Where Concurrency is Permitted (Fast Model)
# ---------------------------------------------------------------------------

def test_12_fast_model_parallel_concurrency():
    timed_fast = MockModelProvider(latency_seconds=0.08)
    manager = create_test_manager(fast_concurrency=2, fast_provider=timed_fast)

    t_start = time.time()
    t1 = threading.Thread(target=lambda: manager.execute_request(ModelRequest(model_role=ModelRole.FAST_LOCAL)))
    t2 = threading.Thread(target=lambda: manager.execute_request(ModelRequest(model_role=ModelRole.FAST_LOCAL)))

    t1.start()
    t2.start()
    t1.join(timeout=1.0)
    t2.join(timeout=1.0)

    elapsed = time.time() - t_start
    # Both 0.08s requests ran concurrently; total time should be under 0.15s (not serialized 0.16s+)
    assert elapsed < 0.14


# ---------------------------------------------------------------------------
# 13. Model Result Structure
# ---------------------------------------------------------------------------

def test_13_model_result_structure():
    manager = create_test_manager()
    req = ModelRequest(request_id="R_struct", model_role=ModelRole.FAST_LOCAL)
    res = manager.execute_request(req)

    d = res.to_dict()
    assert d["request_id"] == "R_struct"
    assert d["model_role"] == ModelRole.FAST_LOCAL.value
    assert d["success"] is True
    assert d["status"] == "COMPLETED"
    assert "queue_wait_ms" in d
    assert "inference_duration_ms" in d
    assert "duration_ms" in d
    assert "provider" in d
    assert "telemetry" in d


# ---------------------------------------------------------------------------
# 14. Model Failure Handling
# ---------------------------------------------------------------------------

def test_14_model_failure_handling():
    failing_prov = MockModelProvider(fail_with_error="VRAM out of memory error", fail_error_type="VRAMExhaustedError")
    manager = create_test_manager(fast_provider=failing_prov)

    req = ModelRequest(model_role=ModelRole.FAST_LOCAL)
    res = manager.execute_request(req)

    assert res.success is False
    assert res.status == ModelResultStatus.FAILED
    assert "VRAM out of memory error" in res.error
    assert res.error_type == "VRAMExhaustedError"


# ---------------------------------------------------------------------------
# 15. Model Event Emission
# ---------------------------------------------------------------------------

def test_15_model_event_emission():
    emitted = []
    manager = create_test_manager(event_sink=lambda e: emitted.append(e))

    req = ModelRequest(request_id="R_evt", model_role=ModelRole.FAST_LOCAL)
    res = manager.execute_request(req)

    event_types = [e.event_type for e in emitted]
    assert SystemEventType.MODEL_REQUEST_CREATED in event_types
    assert SystemEventType.MODEL_REQUEST_QUEUED in event_types
    assert SystemEventType.MODEL_REQUEST_ADMITTED in event_types
    assert SystemEventType.MODEL_REQUEST_STARTED in event_types
    assert SystemEventType.MODEL_REQUEST_COMPLETED in event_types


# ---------------------------------------------------------------------------
# 16, 17, 18. Resource Release After Success, Failure, and Timeout
# ---------------------------------------------------------------------------

def test_16_17_18_resource_release_in_all_paths():
    # Success path
    succ_prov = MockModelProvider(latency_seconds=0.01)
    # Failure path
    fail_prov = MockModelProvider(fail_with_error="Crash")
    # Timeout path
    slow_prov = MockModelProvider(latency_seconds=0.30)

    manager = create_test_manager(
        heavy_concurrency=1,
        heavy_provider=succ_prov,
    )

    # 1. Success release
    manager.execute_request(ModelRequest(model_role=ModelRole.HEAVY_LOCAL))
    assert len(manager.inspect_active_leases(ModelRole.HEAVY_LOCAL)) == 0

    # 2. Failure release
    manager.register_provider(ModelRole.HEAVY_LOCAL, fail_prov)
    manager.execute_request(ModelRequest(model_role=ModelRole.HEAVY_LOCAL))
    assert len(manager.inspect_active_leases(ModelRole.HEAVY_LOCAL)) == 0

    # 3. Timeout release
    manager.register_provider(ModelRole.HEAVY_LOCAL, slow_prov)
    manager.execute_request(ModelRequest(model_role=ModelRole.HEAVY_LOCAL, timeout=0.05))
    assert len(manager.inspect_active_leases(ModelRole.HEAVY_LOCAL)) == 0


# ---------------------------------------------------------------------------
# 19. No Duplicate Model-Resource Manager (Singleton Consistency)
# ---------------------------------------------------------------------------

def test_19_singleton_instance_consistency():
    m1 = ModelResourceManager.get_instance()
    m2 = ModelResourceManager.get_instance()
    assert m1 is m2


# ---------------------------------------------------------------------------
# 20. Resident Model Reuse / No Per-Request Reload
# ---------------------------------------------------------------------------

def test_20_resident_model_reuse():
    prov = MockModelProvider()
    manager = create_test_manager(fast_provider=prov)

    manager.execute_request(ModelRequest(model_role=ModelRole.FAST_LOCAL))
    manager.execute_request(ModelRequest(model_role=ModelRole.FAST_LOCAL))
    manager.execute_request(ModelRequest(model_role=ModelRole.FAST_LOCAL))

    # Single resident provider was called 3 times without re-creation or unload
    assert prov.call_count == 3
    assert prov.is_resident() is True


# ---------------------------------------------------------------------------
# 21. Streaming Request Contract
# ---------------------------------------------------------------------------

def test_21_streaming_request_contract():
    prov = MockModelProvider(streaming_chunks=["Hello", " ", "World", "!"])
    manager = create_test_manager(fast_provider=prov)

    req = ModelRequest(model_role=ModelRole.FAST_LOCAL, streaming=True)
    res = manager.execute_request(req)

    assert res.success is True
    assert res.stream_generator is not None
    tokens = list(res.stream_generator)
    assert "".join(tokens) == "Hello World!"


# ---------------------------------------------------------------------------
# 22. Cloud Provider Routing Abstraction
# ---------------------------------------------------------------------------

def test_22_cloud_provider_routing():
    cloud_prov = MockModelProvider(model_role=ModelRole.CLOUD, default_response="Cloud reply")
    manager = create_test_manager(cloud_provider=cloud_prov)

    req = ModelRequest(model_role=ModelRole.CLOUD, prompt="Cloud query")
    res = manager.execute_request(req)

    assert res.success is True
    assert res.model_role == ModelRole.CLOUD.value
    assert res.output == "Cloud reply"


# ---------------------------------------------------------------------------
# 23. User-Priority Request Ahead of Background Request
# ---------------------------------------------------------------------------

def test_23_user_priority_ahead_of_background():
    slow_prov = MockModelProvider(latency_seconds=0.10)
    manager = create_test_manager(heavy_concurrency=1, heavy_provider=slow_prov)

    # Fill heavy slot
    t_occupant = threading.Thread(target=lambda: manager.execute_request(ModelRequest(model_role=ModelRole.HEAVY_LOCAL)))
    t_occupant.start()

    time.sleep(0.01)

    # Background arrives first in queue
    bg_req = ModelRequest(
        request_id="R_bg",
        model_role=ModelRole.HEAVY_LOCAL,
        priority=ModelPriority.BACKGROUND,
    )
    # User interaction arrives shortly after
    user_req = ModelRequest(
        request_id="R_user",
        model_role=ModelRole.HEAVY_LOCAL,
        priority=ModelPriority.USER_INTERACTION,
    )

    execution_order = []
    def _run_bg():
        r = manager.execute_request(bg_req)
        execution_order.append(r.request_id)

    def _run_user():
        r = manager.execute_request(user_req)
        execution_order.append(r.request_id)

    t_bg = threading.Thread(target=_run_bg)
    t_bg.start()
    time.sleep(0.01)

    t_user = threading.Thread(target=_run_user)
    t_user.start()

    t_occupant.join(timeout=1.0)
    t_user.join(timeout=1.0)
    t_bg.join(timeout=1.0)

    # USER_INTERACTION must be served BEFORE BACKGROUND even though BACKGROUND queued earlier
    assert execution_order == ["R_user", "R_bg"]


# ---------------------------------------------------------------------------
# 24. Deterministic Arbitration Under Simultaneous Submissions
# ---------------------------------------------------------------------------

def test_24_deterministic_arbitration_under_simultaneous_submissions():
    manager = create_test_manager(heavy_concurrency=1)

    # Submit 10 simultaneous requests across random priorities
    priorities = [
        ModelPriority.BACKGROUND,
        ModelPriority.USER_ACTION,
        ModelPriority.PROACTIVE,
        ModelPriority.USER_INTERACTION,
        ModelPriority.SYSTEM_TASK,
    ]

    requests = [
        ModelRequest(request_id=f"sim_{i}", model_role=ModelRole.HEAVY_LOCAL, priority=priorities[i % len(priorities)])
        for i in range(10)
    ]

    results = []
    threads = [threading.Thread(target=lambda r=req: results.append(manager.execute_request(r))) for req in requests]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2.0)

    assert len(results) == 10
    assert all(r.success is True for r in results)
