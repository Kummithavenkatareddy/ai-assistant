"""
WorkflowEngine — Stateless, dependency-aware sequential executor.
"""

import os
import json
import time as time_module
import threading
from logs.logger import logger
from core.workflow_context import (
    WorkflowContext,
    PENDING,
    RUNNING,
    DONE,
    FAILED,
    SKIPPED,
)
from core.events import emit_event, emit_chain_event
from core.request_context import get_request_id

_APP_LAUNCH_DELAY_SEC = 2.0
_metrics_lock = threading.Lock()


from workflows.base.compiler import CompiledWorkflow, WorkflowCompilationStatus


def execute_compiled_workflow(
    compiled_workflow: CompiledWorkflow,
    executor=None,
    context: Optional[WorkflowContext] = None,
) -> dict:
    """
    Execute a CompiledWorkflow sequentially following its validated topological execution order.
    Resolves DataBindings between predecessor outputs and successor inputs dynamically.
    """
    if compiled_workflow.status != WorkflowCompilationStatus.COMPILED:
        logger.error(f"[WorkflowEngine] Cannot execute uncompiled workflow '{compiled_workflow.workflow_id}': status={compiled_workflow.status}")
        return {
            "workflow_id": compiled_workflow.workflow_id,
            "status": "FAILED",
            "reason": f"Workflow is not compiled (status={compiled_workflow.status.value})",
            "summary": {"total_steps": len(compiled_workflow.steps), "done": 0, "failed": 0, "skipped": len(compiled_workflow.steps)},
        }

    total = len(compiled_workflow.steps)
    if total == 0:
        return {"workflow_id": compiled_workflow.workflow_id, "status": "SUCCESS", "summary": {"total_steps": 0, "done": 0, "failed": 0, "skipped": 0}}

    if context is None:
        context = WorkflowContext(total)

    # Initialize all step statuses
    for step in compiled_workflow.steps:
        context.set_status(step.step_id, PENDING)

    emit_chain_event("WORKFLOW_STARTED", {"workflow_id": compiled_workflow.workflow_id, "total_steps": total, "is_multi_app": compiled_workflow.is_multi_app})
    logger.info(f"[WorkflowEngine] Executing compiled workflow '{compiled_workflow.workflow_id}' ({total} steps, multi_app={compiled_workflow.is_multi_app})")

    step_timings = {}
    step_results = {}

    for step_id in compiled_workflow.execution_order:
        step = compiled_workflow.get_step(step_id)
        if not step:
            continue

        # Check dependencies
        if context.has_failed_dependency(step.depends_on):
            logger.warning(f"[WorkflowEngine] Compiled step '{step_id}' SKIPPED due to failed dependencies {step.depends_on}")
            context.set_status(step_id, SKIPPED)
            continue

        if not context.is_dependency_satisfied(step.depends_on):
            logger.error(f"[WorkflowEngine] Compiled step '{step_id}' unsatisfied dependencies {step.depends_on} — SKIPPED")
            context.set_status(step_id, SKIPPED)
            continue

        # Resolve data bindings dynamically from predecessor outputs
        for binding in step.input_bindings:
            bound_val = context.get(f"{binding.source_step_id}:{binding.output_field}")
            if bound_val is not None:
                step.provided_inputs[binding.target_input_name] = bound_val
                logger.info(f"[WorkflowEngine] Resolved data binding for '{step_id}.{binding.target_input_name}' from '{binding.source_step_id}.{binding.output_field}'")

        # Execute step
        context.set_status(step_id, RUNNING)
        start_t = time_module.time()
        logger.info(f"[WorkflowEngine] Executing step '{step_id}': app='{step.application}', action='{step.action}', inputs={step.provided_inputs}")

        # Dispatch to executor or delegate
        exec_status = "success"
        output_payload = {}
        try:
            if executor and hasattr(executor, "execute_compiled_step"):
                res = executor.execute_compiled_step(step)
                if isinstance(res, dict):
                    exec_status = res.get("status", "success")
                    output_payload = res.get("outputs", {})
                elif res is False or res == "failure":
                    exec_status = "failure"
            elif executor and hasattr(executor, "execute"):
                res = executor.execute({"type": step.action, "app": step.application, "params": step.provided_inputs}, f"{step.application} {step.action}")
                if res == "failure":
                    exec_status = "failure"
            else:
                # Default mock/direct execution success
                exec_status = "success"
                # Mock outputs if any output_fields defined
                for out_f in step.output_fields:
                    output_payload[out_f] = f"result_{out_f}_{step_id}"
        except Exception as exc:
            logger.error(f"[WorkflowEngine] Step '{step_id}' failed with exception: {exc}")
            exec_status = "failure"

        duration = round(time_module.time() - start_t, 3)
        step_timings[step_id] = duration

        if exec_status == "success":
            context.set_status(step_id, DONE)
            # Store outputs into context
            for out_f, out_v in output_payload.items():
                context.set(f"{step_id}:{out_f}", out_v)
            logger.info(f"[WorkflowEngine] Step '{step_id}' DONE in {duration}s")
        else:
            context.set_status(step_id, FAILED)
            logger.warning(f"[WorkflowEngine] Step '{step_id}' FAILED in {duration}s")

    summary = context.get_summary()
    summary["timings"] = step_timings
    overall_status = "SUCCESS" if summary["failed"] == 0 and summary["skipped"] == 0 else "FAILED"
    emit_chain_event("WORKFLOW_COMPLETE", {"workflow_id": compiled_workflow.workflow_id, "summary": summary, "status": overall_status})
    context.clear()
    return {
        "workflow_id": compiled_workflow.workflow_id,
        "status": overall_status,
        "summary": summary,
    }


def execute_workflow(
    workflow: list[dict],
    executor,
    context: WorkflowContext,
) -> dict:
    """
    Execute a structured workflow plan sequentially with dependency awareness, retries, and timing tracking.
    """
    total = len(workflow)
    if total == 0:
        return {"total_steps": 0, "statuses": {}}

    # Initialize all steps to PENDING with metrics tracking fields
    for step in workflow:
        context.set_status(step["step_id"], PENDING)
        step["status"] = PENDING
        step["retry_count"] = 0
        step["start_time"] = 0.0
        step["end_time"] = 0.0
        step["duration"] = 0.0
        step["intent"] = None

    emit_chain_event("WORKFLOW_STARTED", {"total_steps": total})
    logger.info(f"[WorkflowEngine] Starting workflow with {total} step(s)")

    step_timings = {}

    for step in workflow:
        step_id = step["step_id"]
        step_type = step["type"]
        depends_on = step["depends_on"]
        source_text = step.get("source_text", "")

        # --- Dependency check ---
        if context.has_failed_dependency(depends_on):
            failed_deps = [
                d for d in depends_on
                if context.get_status(d) in (FAILED, SKIPPED)
            ]
            logger.warning(
                f"[WorkflowEngine] Step {step_id} ({step_type}) SKIPPED — "
                f"failed/skipped dependencies: {failed_deps}"
            )
            context.set_status(step_id, SKIPPED)
            step["status"] = SKIPPED
            emit_chain_event("CHAIN_STEP", {
                "step_id": step_id,
                "total": total,
                "type": step_type,
                "status": SKIPPED,
                "reason": f"Dependency step(s) {failed_deps} failed",
            })
            continue

        if not context.is_dependency_satisfied(depends_on):
            logger.error(
                f"[WorkflowEngine] Step {step_id} ({step_type}) has unsatisfied dependencies "
                f"{depends_on} — marking SKIPPED (safety guard)"
            )
            context.set_status(step_id, SKIPPED)
            step["status"] = SKIPPED
            emit_chain_event("CHAIN_STEP", {
                "step_id": step_id,
                "total": total,
                "type": step_type,
                "status": SKIPPED,
                "reason": "Unsatisfied dependency (sequential guard)",
            })
            continue

        # --- Execute the step with Retry Policy ---
        logger.info(
            f"[WorkflowEngine] Executing step {step_id}/{total}: "
            f"type={step_type}, source='{source_text}'"
        )
        context.set_status(step_id, RUNNING)
        step["status"] = RUNNING
        step["start_time"] = time_module.time()

        emit_chain_event("CHAIN_STEP", {
            "step_id": step_id,
            "total": total,
            "type": step_type,
            "status": RUNNING,
            "source_text": source_text,
        })

        status = "failure"
        max_attempts = 2  # Allows 1 retry on failure
        
        for attempt in range(1, max_attempts + 1):
            if attempt > 1:
                logger.info(f"[WorkflowEngine] Retrying step {step_id} (attempt {attempt}/{max_attempts})...")
                step["retry_count"] = attempt - 1
                context.set_status(step_id, "RETRYING")
                emit_chain_event("CHAIN_STEP", {
                    "step_id": step_id,
                    "total": total,
                    "type": step_type,
                    "status": "RETRYING",
                    "source_text": source_text,
                })
                time_module.sleep(1.0)
                
            status = _execute_single_step(step, executor)
            if status == "success":
                break

        step["end_time"] = time_module.time()
        step["duration"] = round(step["end_time"] - step["start_time"], 3)
        step_timings[step_id] = step["duration"]

        if status == "success":
            context.set_status(step_id, DONE)
            step["status"] = DONE
            output_key = step.get("output_key")
            if output_key:
                context.set(output_key, {"status": status, "type": step_type})

            logger.info(
                f"[WorkflowEngine] Step {step_id} ({step_type}) DONE "
                f"in {step['duration']}s"
            )
            emit_chain_event("CHAIN_STEP", {
                "step_id": step_id,
                "total": total,
                "type": step_type,
                "status": DONE,
                "elapsed_sec": step_timings[step_id],
            })

            # Wait delay after app launch if needed
            if step_type == "OPEN_APP":
                time_module.sleep(_APP_LAUNCH_DELAY_SEC)
        else:
            context.set_status(step_id, FAILED)
            step["status"] = FAILED
            logger.warning(
                f"[WorkflowEngine] Step {step_id} ({step_type}) FAILED "
                f"(status={status}) in {step['duration']}s"
            )
            emit_chain_event("CHAIN_STEP", {
                "step_id": step_id,
                "total": total,
                "type": step_type,
                "status": FAILED,
                "result": status,
                "elapsed_sec": step_timings[step_id],
            })

    # WORKFLOW_COMPLETE event
    summary = context.get_summary()
    summary["timings"] = step_timings
    emit_chain_event("WORKFLOW_COMPLETE", {"summary": summary})
    logger.info(f"[WorkflowEngine] Workflow complete: {summary}")

    # Write Execution Metrics to logs/sam_metrics.json (thread-safe and atomic)
    metrics_path = "logs/sam_metrics.json"
    temp_path = "logs/sam_metrics.json.tmp"
    try:
        with _metrics_lock:
            os.makedirs(os.path.dirname(metrics_path), exist_ok=True)
            existing_metrics = []
            if os.path.exists(metrics_path):
                try:
                    with open(metrics_path, "r", encoding="utf-8") as f:
                        existing_metrics = json.load(f)
                        if not isinstance(existing_metrics, list):
                            existing_metrics = []
                except Exception:
                    existing_metrics = []

            new_entry = {
                "timestamp": time_module.strftime("%Y-%m-%d %H:%M:%S"),
                "request_id": get_request_id(),
                "total_steps": total,
                "summary": summary,
                "steps": [
                    {
                        "step_id": s["step_id"],
                        "type": s["type"],
                        "status": context.get_status(s["step_id"]),
                        "duration": s.get("duration", 0.0),
                        "retry_count": s.get("retry_count", 0),
                        "source_text": s.get("source_text", "")
                    }
                    for s in workflow
                ]
            }
            existing_metrics.append(new_entry)
            existing_metrics = existing_metrics[-100:]  # cap at 100 entries

            # Atomic write via temp file
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(existing_metrics, f, indent=2)
            os.replace(temp_path, metrics_path)
    except Exception as exc:
        logger.error(f"[WorkflowEngine] Failed to write metrics: {exc}")
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass

    context.clear()
    return summary


def _execute_single_step(step: dict, executor) -> str:
    """
    Execute a single workflow step via the ActionExecutor.
    """
    step_type = step["type"]
    source_text = step.get("source_text", "")

    try:
        emit_event("EXECUTING", {"action": step_type, "text": source_text})

        # 1. IntentRouter direct match
        if "_resolved_intent" in step:
            step["intent"] = step["_resolved_intent"]
            return executor.execute(step["_resolved_intent"], source_text)

        # 2. RuleEngine resolved IntentResult
        if "_resolved_result" in step:
            step["intent"] = step["_resolved_result"]
            return executor.execute(step["_resolved_result"], source_text)

        # 3. GEMINI_FALLBACK — resolve at execution time (single Gemini call)
        from core.llm_router import route_intent as analyze_intent
        intent_result = analyze_intent(source_text)
        if intent_result:
            step["intent"] = intent_result
            return executor.execute(intent_result, source_text)
        else:
            logger.warning(
                f"[WorkflowEngine] GEMINI_FALLBACK for '{source_text}' returned no result"
            )
            return "failure"

    except Exception as exc:
        logger.error(f"[WorkflowEngine] Exception executing step {step['step_id']}: {exc}")
        return "error"
