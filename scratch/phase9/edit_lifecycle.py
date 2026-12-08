from pathlib import Path
p = Path('core/orchestrator.py')
s = p.read_text(encoding='utf-8')
start = s.index('    def submit_task(\n')
end = s.index('    def recover_durable_queue(', start)
replacement = '''    def submit_task(self, request, session_id="default_session", conversation_id="default_conversation",
                    wait_for_completion=False, timeout=None):
        """Durable idempotent admission; the scheduler callback owns parent aggregation."""
        from contracts.agents.orchestration import OrchestrationRequest, OrchestrationResponse, FinalTaskResult, FinalTaskOutcome
        from contracts.task_state import CanonicalTaskState
        if isinstance(request, str):
            req = OrchestrationRequest(goal=request, session_id=session_id, conversation_id=conversation_id)
        elif isinstance(request, dict):
            req = OrchestrationRequest.from_dict(request)
        else:
            req = OrchestrationRequest.model_validate(request)
        store = self.get_task_store()
        state = CanonicalTaskState(task_id=req.task_id, goal=req.goal, session_id=req.session_id,
                                   conversation_id=req.conversation_id, status="QUEUED", variables=req.parameters)
        if not store.create_canonical_task_once(state):
            existing = store.get_canonical_task(req.task_id)
            if not existing or existing.goal != req.goal or existing.session_id != req.session_id:
                raise ValueError("Request identity conflicts with existing task")
            return OrchestrationResponse(task_id=req.task_id, status=existing.status, accepted=True,
                                         message="Previously admitted request")
        store.persist_lifecycle_event(req.task_id, "REQUEST_ACCEPTED", req.model_dump(mode="json"))
        return self._plan_and_schedule(req, wait_for_completion, timeout)

    def _plan_and_schedule(self, req, wait_for_completion=False, timeout=None):
        from contracts.agents.orchestration import OrchestrationResponse, FinalTaskResult, FinalTaskOutcome
        from core.task_graph.task_graph import TaskGraph
        from dataclasses import replace
        store = self.get_task_store()
        current = store.get_canonical_task(req.task_id)
        if current.status != "PLANNING":
            if not store.transition_canonical_task(req.task_id, "PLANNING", from_state=current.status,
                                                   reason="Canonical planning")[0]:
                return OrchestrationResponse(task_id=req.task_id, status=current.status, accepted=False,
                                             message="Task cannot enter planning")
        try:
            original = _contract_to_task_graph(self.plan_task_graph(req.goal, session_id=req.session_id,
                                                                   request_id=req.task_id))
            original.validate()
            if not original.tasks:
                raise ValueError("Empty execution plan")
            previous = store.get_latest_task_plan(req.task_id)
            version = previous["version"] + 1 if previous else 1
            plan_id = f"plan_{req.task_id}_v{version}"
            graph = TaskGraph(graph_id=plan_id, session_id=req.session_id)
            ids = {task.task_id: f"{req.task_id}:v{version}:{task.task_id}" for task in original.get_all_tasks()}
            for task in original.get_all_tasks():
                identity = {"parent_task_id": req.task_id, "plan_id": plan_id, "plan_version": str(version),
                            "step_id": task.step_id or task.task_id,
                            "correlation_id": req.metadata.get("correlation_id", req.task_id),
                            "conversation_id": req.conversation_id}
                child = replace(task, task_id=ids[task.task_id], parent_task_id=req.task_id,
                                step_id=identity["step_id"], session_id=req.session_id,
                                dependencies=[ids[d] for d in task.dependencies], dependents=[],
                                input_context={**task.input_context, **identity})
                graph.add_task(child)
            for task in original.get_all_tasks():
                for dependency in task.dependencies:
                    graph.add_dependency(ids[task.task_id], ids[dependency])
            graph.validate()
            if not store.save_task_plan(plan_id, req.task_id, version, graph.to_dict()):
                raise RuntimeError("Plan persistence failed")
            if not store.transition_canonical_task(req.task_id, "RUNNING", from_state="PLANNING",
                                                   reason="Validated plan scheduled")[0]:
                return OrchestrationResponse(task_id=req.task_id, accepted=False, status=store.get_canonical_task(req.task_id).status,
                                             message="Task changed during planning")
            return self._schedule_parent(req, graph, wait_for_completion, timeout)
        except Exception as exc:
            store.transition_canonical_task(req.task_id, "FAILED", reason=f"Planning/admission failed: {type(exc).__name__}")
            store.persist_lifecycle_event(req.task_id, "ADMISSION_FAILED", {"error_type": type(exc).__name__})
            return FinalTaskResult(task_id=req.task_id, session_id=req.session_id, conversation_id=req.conversation_id,
                                   goal=req.goal, outcome=FinalTaskOutcome.FAILED, summary=str(exc))

    def _schedule_parent(self, req, graph, wait_for_completion=False, timeout=None):
        from contracts.agents.orchestration import OrchestrationResponse
        scheduler = self.get_scheduler()
        done = threading.Event()
        result = []
        def finish(graph_result):
            try:
                result.append(self._finalize_parent(req, graph, graph_result))
            finally:
                done.set()
        admission = scheduler.submit_graph(graph, request_id=req.metadata.get("request_id"), on_complete=finish)
        if not admission.accepted:
            raise RuntimeError(admission.error or "Scheduler rejected plan")
        if wait_for_completion and done.wait(timeout or 60.0):
            return result[0]
        current = self.get_task_store().get_canonical_task(req.task_id)
        return OrchestrationResponse(task_id=req.task_id, status=current.status, accepted=True,
                                     plan_id=graph.graph_id, message="Durable task admitted")

    def _finalize_parent(self, req, graph, graph_result):
        from contracts.agents.orchestration import FinalTaskResult, FinalTaskOutcome
        store = self.get_task_store()
        results = graph_result.task_results
        expected = {task.task_id for task in graph.get_all_tasks()}
        if set(results) != expected:
            raise ValueError("Parent aggregation missing or unexpected step result")
        unknown = any("OUTCOME_UNKNOWN" in str(r.get("execution_status")) for r in results.values())
        verified = [tid for tid, r in results.items() if r.success and r.verified]
        failed = [tid for tid, r in results.items() if not r.success]
        if unknown:
            outcome = FinalTaskOutcome.OUTCOME_UNKNOWN
        elif graph_result.cancelled_tasks:
            outcome = FinalTaskOutcome.CANCELLED
        elif len(verified) == len(expected):
            outcome = FinalTaskOutcome.COMPLETED
        elif failed:
            outcome = FinalTaskOutcome.PARTIALLY_COMPLETED if verified else FinalTaskOutcome.FAILED
        else:
            outcome = FinalTaskOutcome.WAITING_FOR_USER
        final = FinalTaskResult(task_id=req.task_id, session_id=req.session_id, conversation_id=req.conversation_id,
                               goal=req.goal, outcome=outcome, summary=f"Task outcome: {outcome.value}",
                               completed_steps=verified, failed_steps=failed)
        current = store.get_canonical_task(req.task_id)
        if current.status == "RUNNING":
            store.transition_canonical_task(req.task_id, "VERIFYING", from_state="RUNNING", reason="Aggregating verified steps")
        success, _, updated = store.transition_canonical_task(req.task_id, final.canonical_task_state.value,
            from_state="VERIFYING", reason=final.summary, updates={"recovery_state": {"final_result": final.to_dict()}})
        if success:
            payload = {**final.to_dict(), "correlation_id": req.metadata.get("correlation_id", req.task_id),
                       "plan_id": graph.graph_id, "task_version": updated.task_version}
            sequence = store.persist_lifecycle_event(req.task_id, "PARENT_FINALIZED", payload)
            emit_event("ORCHESTRATOR_TASK_FINALIZED", {**payload, "sequence": sequence})
        return final

'''
p.write_text(s[:start] + replacement + s[end:], encoding='utf-8')
