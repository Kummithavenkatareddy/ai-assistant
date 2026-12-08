from pathlib import Path
p=Path('core/orchestrator.py')
s=p.read_text(encoding='utf-8')
a=s.index('    def recover_durable_queue(')
b=s.index('    def cancel_task(',a)
s=s[:a]+'''    def recover_durable_queue(self):
        """Reconstruct safe work from original plans and durable execution evidence."""
        from contracts.agents.orchestration import OrchestrationRequest
        from contracts.agents.execution import StepExecutionReport
        from contracts.action_result import ActionResult
        from core.task_graph.task import Task
        from core.task_graph.task_graph import TaskGraph
        from core.task_graph.states import TaskStatus
        store = self.get_task_store()
        scheduler = self.get_scheduler()
        recovered = []
        for parent in store.get_nonterminal_canonical_tasks():
            tid = parent.task_id
            if parent.parent_task_id:
                continue
            events = store.get_task_events(tid, limit=100000)
            admission = next((event["payload"] for event in events if event["event_type"] == "REQUEST_ACCEPTED"), None)
            req = OrchestrationRequest.from_dict(admission) if admission else OrchestrationRequest(
                task_id=tid, goal=parent.goal, session_id=parent.session_id, conversation_id=parent.conversation_id)
            plan = store.get_latest_task_plan(tid)
            if plan and scheduler.inspect_graph(plan["plan_id"]) is not None:
                continue
            if parent.status in ("WAITING_FOR_USER", "OUTCOME_UNKNOWN", "PAUSED"):
                continue
            try:
                if not plan:
                    if parent.status not in ("CREATED", "QUEUED", "PLANNING"):
                        raise ValueError("Active parent has no durable plan")
                    if parent.status == "CREATED":
                        store.transition_canonical_task(tid, "QUEUED", from_state="CREATED", reason="Recovery admission")
                    self._plan_and_schedule(req)
                    action = "PLANNING_RESUMED"
                else:
                    data = plan["plan_data"]
                    if not isinstance(data.get("tasks"), list) or not data["tasks"]:
                        raise ValueError("Invalid persisted plan")
                    reports = {event["payload"]["child_task_id"]: event["payload"]["report"]
                               for event in events if event["event_type"] == "EXECUTION_REPORT"
                               and event["payload"].get("plan_id") == plan["plan_id"]}
                    invoking = {event["payload"]["child_task_id"] for event in events
                                if event["event_type"] == "STEP_INVOKING" and event["payload"].get("plan_id") == plan["plan_id"]}
                    attempts = store.get_task_execution_attempts(tid)
                    for step in data["tasks"]:
                        attempts.extend(store.get_task_execution_attempts(step["task_id"]))
                    unknown = bool(invoking - reports.keys()) or any(
                        attempt["status"] in ("INVOKING", "OUTCOME_UNKNOWN") for attempt in attempts)
                    unknown = unknown or any(report["outcome"] == "OUTCOME_UNKNOWN" for report in reports.values())
                    if unknown:
                        store.transition_canonical_task(tid, "OUTCOME_UNKNOWN", reason="Recovery preserved uncertain invocation")
                        action = "PRESERVED_OUTCOME_UNKNOWN"
                    else:
                        graph = TaskGraph(graph_id=plan["plan_id"], session_id=parent.session_id)
                        for step in data["tasks"]:
                            if step.get("parent_task_id") != tid:
                                raise ValueError("Persisted child/parent binding mismatch")
                            child = Task(task_id=step["task_id"], parent_task_id=tid,
                                step_id=step["step_id"], session_id=parent.session_id, goal=step["goal"],
                                tool_name=step["tool_name"], tool_arguments=step["tool_arguments"],
                                input_context=step["input_context"], required_resources=step["required_resources"],
                                timeout=step["timeout"], retry_policy={"max_retries": 0})
                            if child.task_id in reports:
                                report = StepExecutionReport.from_dict(reports[child.task_id])
                                child.attempt_id = report.attempt_id
                                result = report.to_action_result()
                                if report.is_success:
                                    result = scheduler._verify_assigned_step(child, result)
                                child.result = result
                                child.transition_to(TaskStatus.COMPLETED if result.verified else TaskStatus.FAILED, force=True)
                            graph.add_task(child)
                        for step in data["tasks"]:
                            for dependency in step["dependencies"]:
                                graph.add_dependency(step["task_id"], dependency)
                        graph.validate()
                        if parent.status == "QUEUED":
                            store.transition_canonical_task(tid, "PLANNING", from_state="QUEUED", reason="Recover validated plan")
                        current = store.get_canonical_task(tid)
                        if current.status in ("PLANNING", "VERIFYING", "RECOVERING"):
                            store.transition_canonical_task(tid, "RUNNING", from_state=current.status, reason="Recover original plan")
                        self._schedule_parent(req, graph)
                        action = "PLAN_RESUMED"
                store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": action})
                recovered.append({"task_id": tid, "action": action})
            except Exception as exc:
                store.persist_lifecycle_event(tid, "RECOVERY_FAILED", {"error_type": type(exc).__name__})
                raise RuntimeError(f"Recovery failed for {tid}") from exc
        return {"recovered_count": len(recovered), "tasks": recovered}

'''+s[b:]
p.write_text(s,encoding='utf-8')
