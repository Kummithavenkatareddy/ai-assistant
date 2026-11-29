"""
Canonical Model Resource Manager for Sam V2.
Arbitrates local GPU/CPU compute and cloud fallbacks with deterministic priority queuing,
concurrency limits, resident model reuse, cooperative cancellation, and observable events.
"""

from __future__ import annotations
import threading
import time
import uuid
import heapq
from typing import Dict, List, Optional, Any, Union, Callable

from logs.logger import logger
from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from providers.resource_manager.interfaces import IModelResourceManager, IModelProvider
from providers.resource_manager.requests import (
    ModelRequest,
    ModelRole,
    ModelKind,
    ModelPriority,
    ModelLease,
)
from providers.resource_manager.results import ModelResult, ModelResultStatus
from providers.resource_manager.policies import (
    ModelConcurrencyPolicy,
    ModelResourcePolicyConfig,
    PreemptionPolicy,
)
from providers.resource_manager.providers import MockModelProvider, LocalEngineProvider, CloudModelProvider


class ModelResourceManager(IModelResourceManager):
    """
    Authoritative, deterministic model compute arbitrator for Sam V2.
    
    Principles:
    1. LLM is NOT the scheduler — deterministic Python code controls access, priority, and resources.
    2. One canonical authority for model inference capacity.
    3. Fast Local (1.7B) and Heavy Local (7B VL) operate on separate logical concurrency pools.
    4. Resident model policy: models remain loaded and warm across requests (zero per-request load/unload).
    5. Priority-driven queueing with stable FIFO tie-breaking via monotonic sequence numbers.
    6. Strict cooperative cancellation and distinct queue vs execution timeout semantics.
    """

    _instance: Optional["ModelResourceManager"] = None
    _singleton_lock = threading.Lock()

    def __init__(
        self,
        config: Optional[ModelResourcePolicyConfig] = None,
        providers: Optional[Dict[ModelRole, IModelProvider]] = None,
        event_sink: Optional[Callable[[SystemEvent], None]] = None,
    ):
        self.config = config or ModelResourcePolicyConfig()
        self.event_sink = event_sink

        self._lock = threading.RLock()
        self._conditions: Dict[ModelRole, threading.Condition] = {
            ModelRole.FAST_LOCAL: threading.Condition(self._lock),
            ModelRole.HEAVY_LOCAL: threading.Condition(self._lock),
            ModelRole.CLOUD: threading.Condition(self._lock),
        }

        # Priority queues per role: list of ModelRequest
        self._queues: Dict[ModelRole, List[ModelRequest]] = {
            ModelRole.FAST_LOCAL: [],
            ModelRole.HEAVY_LOCAL: [],
            ModelRole.CLOUD: [],
        }

        # Active leases per role: lease_id -> ModelLease
        self._active_leases: Dict[ModelRole, Dict[str, ModelLease]] = {
            ModelRole.FAST_LOCAL: {},
            ModelRole.HEAVY_LOCAL: {},
            ModelRole.CLOUD: {},
        }

        # Registry of in-flight and queued requests: request_id -> (ModelRole, ModelRequest)
        self._all_requests: Dict[str, tuple[ModelRole, ModelRequest]] = {}

        # Monotonic sequence counter for stable FIFO tie-breaking
        self._sequence_counter: int = 0

        # Providers registry
        self._providers: Dict[ModelRole, IModelProvider] = providers or {
            ModelRole.FAST_LOCAL: LocalEngineProvider(ModelRole.FAST_LOCAL),
            ModelRole.HEAVY_LOCAL: LocalEngineProvider(ModelRole.HEAVY_LOCAL),
            ModelRole.CLOUD: CloudModelProvider(),
        }

        # Telemetry
        self._total_requests_served = 0
        self._total_timeouts = 0
        self._total_cancellations = 0

    @classmethod
    def get_instance(cls) -> "ModelResourceManager":
        """Singleton accessor matching Sam V2 architecture patterns."""
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Testing utility to reset singleton state."""
        with cls._singleton_lock:
            cls._instance = None

    def register_provider(self, role: ModelRole, provider: IModelProvider) -> None:
        """Registers or overrides a model provider for a logical role."""
        with self._lock:
            canonical_role = ModelRole.normalize(role)
            self._providers[canonical_role] = provider

    # -----------------------------------------------------------------------
    # Public Execution and Arbitration API
    # -----------------------------------------------------------------------

    def execute_request(self, request: ModelRequest) -> ModelResult:
        """
        Synchronously arbitrates and executes a model request.
        1. Validates and enqueues request with monotonic sequence number.
        2. Waits on priority condition until concurrency slot opens.
        3. Executes provider inference under cooperative lease.
        4. Releases lease in finally block and returns typed ModelResult.
        """
        role = ModelRole.normalize(request.model_role)
        policy = self.config.get_policy(role)
        t_enter_queue = time.monotonic()

        # Step 1: Assign sequence number and validate queue depth
        with self._lock:
            self._sequence_counter += 1
            request.sequence_number = self._sequence_counter
            request.model_role = role

            # Check pre-cancellation
            if request.cancellation_token and request.cancellation_token.is_cancelled:
                self._emit_event(SystemEventType.MODEL_REQUEST_CANCELLED, request, {
                    "reason": request.cancellation_token.cancellation_reason or "Pre-cancelled"
                })
                return ModelResult.cancellation_result(
                    request_id=request.request_id,
                    model_role=role.value,
                    reason=request.cancellation_token.cancellation_reason or "Cancelled before queueing",
                    provider=self._get_provider_name(role),
                )

            # Check queue depth
            current_q = self._queues[role]
            if len(current_q) >= policy.max_queue_depth:
                self._emit_event(SystemEventType.MODEL_REQUEST_FAILED, request, {
                    "error": f"Queue depth limit ({policy.max_queue_depth}) exceeded for role '{role.value}'"
                })
                return ModelResult.failure_result(
                    request_id=request.request_id,
                    model_role=role.value,
                    error=f"Queue depth limit ({policy.max_queue_depth}) exceeded for role '{role.value}'",
                    error_type="QueueOverflowError",
                    provider=self._get_provider_name(role),
                )

            # Insert into priority queue
            heapq.heappush(current_q, request)
            self._all_requests[request.request_id] = (role, request)
            self._emit_event(SystemEventType.MODEL_REQUEST_CREATED, request, {})
            self._emit_event(SystemEventType.MODEL_REQUEST_QUEUED, request, {
                "queue_position": len(current_q),
                "priority": request.priority.name,
            })

        # Step 2: Await Admission (Priority Arbitration)
        lease: Optional[ModelLease] = None
        cond = self._conditions[role]

        timeout_budget = request.timeout if request.timeout is not None else policy.default_timeout_seconds

        with cond:
            while True:
                # Check cancellation while queued
                if request.cancellation_token and request.cancellation_token.is_cancelled:
                    self._remove_from_queue_locked(role, request.request_id)
                    q_wait_ms = (time.monotonic() - t_enter_queue) * 1000.0
                    self._total_cancellations += 1
                    self._emit_event(SystemEventType.MODEL_REQUEST_CANCELLED, request, {
                        "reason": request.cancellation_token.cancellation_reason
                    })
                    return ModelResult.cancellation_result(
                        request_id=request.request_id,
                        model_role=role.value,
                        reason=request.cancellation_token.cancellation_reason or "Cancelled while queued",
                        queue_wait_ms=q_wait_ms,
                        provider=self._get_provider_name(role),
                    )

                # Check queue timeout
                elapsed_queue = time.monotonic() - t_enter_queue
                remaining_time = timeout_budget - elapsed_queue
                if remaining_time <= 0:
                    self._remove_from_queue_locked(role, request.request_id)
                    q_wait_ms = elapsed_queue * 1000.0
                    self._total_timeouts += 1
                    self._emit_event(SystemEventType.MODEL_REQUEST_TIMEOUT, request, {
                        "timeout_phase": "QUEUE_TIMEOUT",
                        "wait_ms": q_wait_ms,
                    })
                    return ModelResult.timeout_result(
                        request_id=request.request_id,
                        model_role=role.value,
                        timeout_type="QUEUE_TIMEOUT",
                        reason=f"Queue wait exceeded timeout of {timeout_budget}s",
                        queue_wait_ms=q_wait_ms,
                        provider=self._get_provider_name(role),
                    )

                # Check if this request is at the head of the priority queue AND capacity is available
                current_q = self._queues[role]
                active_count = len(self._active_leases[role])

                if current_q and current_q[0].request_id == request.request_id and active_count < policy.max_concurrent_leases:
                    # Pop from queue and award lease
                    heapq.heappop(current_q)
                    lease = ModelLease(
                        lease_id=f"mlease_{uuid.uuid4().hex[:8]}",
                        model_role=role,
                        owner_id=request.request_id,
                        acquired_at=time.time(),
                    )
                    self._active_leases[role][lease.lease_id] = lease
                    break

                # Otherwise block and wait
                cond.wait(timeout=min(remaining_time, 0.1))

        # Request successfully admitted!
        t_admitted = time.monotonic()
        q_wait_ms = (t_admitted - t_enter_queue) * 1000.0
        self._emit_event(SystemEventType.MODEL_REQUEST_ADMITTED, request, {
            "queue_wait_ms": q_wait_ms,
            "lease_id": lease.lease_id,
        })
        self._emit_event(SystemEventType.MODEL_REQUEST_STARTED, request, {
            "lease_id": lease.lease_id,
        })

        # Step 3: Execute Model Provider under Lease
        t_infer_start = time.monotonic()
        result: ModelResult

        try:
            provider = self._providers.get(role)
            if provider is None:
                raise RuntimeError(f"No provider registered for model role '{role.value}'")

            # Check cooperative cancellation right before execution
            if request.cancellation_token and request.cancellation_token.is_cancelled:
                dur_ms = (time.monotonic() - t_infer_start) * 1000.0
                result = ModelResult.cancellation_result(
                    request_id=request.request_id,
                    model_role=role.value,
                    reason=request.cancellation_token.cancellation_reason,
                    queue_wait_ms=q_wait_ms,
                    inference_duration_ms=dur_ms,
                    provider=provider.get_model_identifier(),
                    model_identifier=provider.get_model_identifier(),
                )
            else:
                # Set up execution timeout guard if remaining budget
                infer_budget = timeout_budget - (t_infer_start - t_enter_queue)
                to_timer = None
                timed_out_event = threading.Event()
                if infer_budget > 0:
                    def _on_exec_timeout():
                        timed_out_event.set()
                        if request.cancellation_token:
                            request.cancellation_token.cancel(f"Inference execution exceeded timeout budget")
                    to_timer = threading.Timer(infer_budget, _on_exec_timeout)
                    to_timer.daemon = True
                    to_timer.start()

                try:
                    result = provider.execute(request)
                finally:
                    if to_timer:
                        to_timer.cancel()

                infer_ms = (time.monotonic() - t_infer_start) * 1000.0
                total_ms = (time.monotonic() - t_enter_queue) * 1000.0

                if timed_out_event.is_set():
                    result = ModelResult.timeout_result(
                        request_id=request.request_id,
                        model_role=role.value,
                        timeout_type="EXECUTION_TIMEOUT",
                        reason=f"Model inference execution exceeded {timeout_budget}s total budget",
                        queue_wait_ms=q_wait_ms,
                        inference_duration_ms=infer_ms,
                        provider=provider.get_model_identifier(),
                        model_identifier=provider.get_model_identifier(),
                    )
                else:
                    result.queue_wait_ms = q_wait_ms
                    result.inference_duration_ms = infer_ms
                    result.duration_ms = total_ms
                    result.telemetry["queue_wait_ms"] = round(q_wait_ms, 2)
                    result.telemetry["inference_duration_ms"] = round(infer_ms, 2)
                    result.telemetry["total_duration_ms"] = round(total_ms, 2)
                    result.telemetry["priority"] = request.priority.name
                    result.telemetry["sequence_number"] = request.sequence_number

        except Exception as exc:
            infer_ms = (time.monotonic() - t_infer_start) * 1000.0
            total_ms = (time.monotonic() - t_enter_queue) * 1000.0
            logger.error(f"[ModelResourceManager] Inference error on '{request.request_id}': {exc}")
            result = ModelResult.failure_result(
                request_id=request.request_id,
                model_role=role.value,
                error=str(exc),
                error_type=type(exc).__name__,
                duration_ms=total_ms,
                queue_wait_ms=q_wait_ms,
                inference_duration_ms=infer_ms,
                provider=self._get_provider_name(role),
            )

        finally:
            # Step 4: Guarantee Lease Release in finally
            self.release_lease(lease)
            with self._lock:
                self._all_requests.pop(request.request_id, None)
                self._total_requests_served += 1

            # Emit appropriate completion event
            if result.status == ModelResultStatus.COMPLETED:
                self._emit_event(SystemEventType.MODEL_REQUEST_COMPLETED, request, {
                    "duration_ms": result.duration_ms,
                    "inference_duration_ms": result.inference_duration_ms,
                })
            elif result.status == ModelResultStatus.TIMEOUT:
                self._emit_event(SystemEventType.MODEL_REQUEST_TIMEOUT, request, {
                    "error": result.error,
                    "timeout_phase": result.error_type,
                })
            elif result.status == ModelResultStatus.CANCELLED:
                self._emit_event(SystemEventType.MODEL_REQUEST_CANCELLED, request, {
                    "reason": result.error
                })
            else:
                self._emit_event(SystemEventType.MODEL_REQUEST_FAILED, request, {
                    "error": result.error,
                    "error_type": result.error_type,
                })

        return result

    # -----------------------------------------------------------------------
    # Lease Management
    # -----------------------------------------------------------------------

    def acquire_lease(
        self,
        request: ModelRequest,
        timeout: Optional[float] = None
    ) -> Optional[ModelLease]:
        """
        Direct lease acquisition method implementing IModelResourceManager.
        """
        role = ModelRole.normalize(request.model_role)
        policy = self.config.get_policy(role)
        t_start = time.monotonic()
        budget = timeout if timeout is not None else policy.default_timeout_seconds
        cond = self._conditions[role]

        with self._lock:
            self._sequence_counter += 1
            request.sequence_number = self._sequence_counter
            request.model_role = role
            heapq.heappush(self._queues[role], request)
            self._all_requests[request.request_id] = (role, request)

        with cond:
            while True:
                if request.cancellation_token and request.cancellation_token.is_cancelled:
                    self._remove_from_queue_locked(role, request.request_id)
                    with self._lock:
                        self._all_requests.pop(request.request_id, None)
                    return None

                elapsed = time.monotonic() - t_start
                if elapsed >= budget:
                    self._remove_from_queue_locked(role, request.request_id)
                    with self._lock:
                        self._all_requests.pop(request.request_id, None)
                    return None

                current_q = self._queues[role]
                active_count = len(self._active_leases[role])

                if current_q and current_q[0].request_id == request.request_id and active_count < policy.max_concurrent_leases:
                    heapq.heappop(current_q)
                    lease = ModelLease(
                        lease_id=f"mlease_{uuid.uuid4().hex[:8]}",
                        model_role=role,
                        owner_id=request.request_id,
                        acquired_at=time.time(),
                    )
                    self._active_leases[role][lease.lease_id] = lease
                    return lease

                cond.wait(timeout=min(budget - elapsed, 0.05))

    def release_lease(self, lease: Optional[ModelLease]) -> None:
        """
        Releases an active model lease and notifies waiting requests.
        """
        if lease is None:
            return

        role = ModelRole.normalize(lease.model_role)
        cond = self._conditions[role]

        with cond:
            lease.released_at = time.time()
            self._active_leases[role].pop(lease.lease_id, None)
            # Wake up waiting threads for this role
            cond.notify_all()

    # -----------------------------------------------------------------------
    # Cancellation and Inspection
    # -----------------------------------------------------------------------

    def cancel_request(self, request_id: str, reason: str = "Request cancelled") -> bool:
        """
        Cancels a queued or in-progress model request.
        """
        with self._lock:
            info = self._all_requests.get(request_id)
            if not info:
                return False

            role, req = info
            # Trigger cancellation token if present
            if req.cancellation_token:
                req.cancellation_token.cancel(reason)

            # If still queued, remove and notify
            removed = self._remove_from_queue_locked(role, request_id)
            if removed:
                self._all_requests.pop(request_id, None)
                cond = self._conditions[role]
                with cond:
                    cond.notify_all()
                self._emit_event(SystemEventType.MODEL_REQUEST_CANCELLED, req, {"reason": reason})
                return True

            return True

    def inspect_queue(self, role_or_kind: Optional[Union[ModelRole, ModelKind, str]] = None) -> List[ModelRequest]:
        """Returns snapshot of current waiting queue."""
        with self._lock:
            if role_or_kind is None:
                all_queued: List[ModelRequest] = []
                for q in self._queues.values():
                    all_queued.extend(list(q))
                return sorted(all_queued)
            role = ModelRole.normalize(role_or_kind)
            return sorted(list(self._queues.get(role, [])))

    def inspect_active_leases(self, role_or_kind: Optional[Union[ModelRole, ModelKind, str]] = None) -> List[ModelLease]:
        """Returns snapshot of current active leases."""
        with self._lock:
            if role_or_kind is None:
                all_leases: List[ModelLease] = []
                for leases in self._active_leases.values():
                    all_leases.extend(list(leases.values()))
                return all_leases
            role = ModelRole.normalize(role_or_kind)
            return list(self._active_leases.get(role, {}).values())

    def get_status(self) -> Dict[str, Any]:
        """Returns comprehensive status across all model roles."""
        with self._lock:
            status: Dict[str, Any] = {
                "total_served": self._total_requests_served,
                "total_timeouts": self._total_timeouts,
                "total_cancellations": self._total_cancellations,
                "roles": {},
            }
            for role in (ModelRole.FAST_LOCAL, ModelRole.HEAVY_LOCAL, ModelRole.CLOUD):
                pol = self.config.get_policy(role)
                prov = self._providers.get(role)
                status["roles"][role.value] = {
                    "max_concurrent": pol.max_concurrent_leases,
                    "active_leases": len(self._active_leases[role]),
                    "queued_requests": len(self._queues[role]),
                    "provider": prov.get_model_identifier() if prov else "NONE",
                    "available": prov.is_available() if prov else False,
                    "resident": prov.is_resident() if prov else False,
                }
            return status

    # -----------------------------------------------------------------------
    # Helper Methods
    # -----------------------------------------------------------------------

    def _remove_from_queue_locked(self, role: ModelRole, request_id: str) -> bool:
        """Removes a request from the role priority queue."""
        q = self._queues[role]
        initial_len = len(q)
        self._queues[role] = [r for r in q if r.request_id != request_id]
        heapq.heapify(self._queues[role])
        return len(self._queues[role]) < initial_len

    def _get_provider_name(self, role: ModelRole) -> str:
        prov = self._providers.get(role)
        return prov.get_model_identifier() if prov else "UNKNOWN"

    def _emit_event(
        self,
        event_type: SystemEventType,
        request: ModelRequest,
        payload: Dict[str, Any],
    ) -> None:
        """Emits non-blocking SystemEvent without triggering recursive scheduling."""
        event = SystemEvent.create(
            event_type=event_type,
            payload={
                **payload,
                "request_id": request.request_id,
                "model_role": request.model_role.value if isinstance(request.model_role, ModelRole) else str(request.model_role),
                "priority": request.priority.name,
                "task_id": request.task_id,
            },
            session_id=request.session_id,
            source="ModelResourceManager",
        )
        if self.event_sink:
            try:
                self.event_sink(event)
            except Exception as exc:
                logger.debug(f"[ModelResourceManager] Event sink notification error: {exc}")
