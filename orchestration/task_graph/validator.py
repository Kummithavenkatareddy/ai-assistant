"""
Strict TaskGraph Validation Engine for Phase C.

Implements authoritative multi-layer plan validation:
A. JSON / schema validation
B. Task ID uniqueness
C. Dependency existence
D. Cycle detection
E. Workflow type validation
F. Operation validation against capability/workflow registries
G. Required input validation
H. Resource validation against registered resources
I. Completion criteria validation
J. Verification policy validation
K. Safety / permission validation
"""

from __future__ import annotations

import json
from typing import Dict, List, Optional, Set, Any, Tuple

from contracts.task_graph import (
    TaskNode,
    TaskGraphContract,
    TaskDependency,
    TaskStatus,
    TaskPriority,
    WorkflowType,
)


class PlanValidationError(Exception):
    """Raised when a task graph plan violates schema, dependency, semantic, or safety contracts."""
    def __init__(self, message: str, errors: Optional[List[str]] = None):
        super().__init__(message)
        self.errors = errors or [message]


# Canonical set of valid resources
VALID_RESOURCES: Set[str] = {
    "DESKTOP_INPUT",
    "SPOTIFY",
    "WHATSAPP",
    "BROWSER",
    "MICROPHONE",
    "SPEAKER",
    "LLM",
    "CPU",
    "GPU",
    "NPU",
    "FILESYSTEM",
    "TERMINAL",
    "NETWORK",
    "VISION",
    "CHROME_WINDOW",
    "MEMORY",
    "TTS",
    "AI_REASONING",
}

# Canonical allowed operations per workflow domain
ALLOWED_OPERATIONS: Dict[str, Set[str]] = {
    "spotify": {
        "open_app",
        "verify_ready",
        "verify_readiness",
        "search",
        "spotify_search",
        "select_result",
        "play",
        "spotify_play",
        "pause",
        "resume",
        "next_track",
        "previous_track",
        "spotify_next",
        "spotify_prev",
        "spotify_pause",
        "spotify_resume",
        "volume_up",
        "volume_down",
        "shortcut",
        "verify_playback",
    },
    "whatsapp": {
        "resolve_contact",
        "open_app",
        "open_whatsapp",
        "search_contact",
        "match_contact",
        "open_conversation",
        "verify_chat",
        "verify_conversation",
        "locate_message_box",
        "compose_message",
        "check_permission",
        "confirmation",
        "send_message",
        "whatsapp_send",
        "verify_sent",
    },
    "browser": {
        "perform_web_task",
        "web_task",
        "run_web_task",
        "open_browser",
        "open_app",
        "navigate",
        "open_url",
        "search",
        "browser_search",
        "search_buses",
        "extract_results",
        "normalize_results",
        "return_results",
        "verify_browser",
        "verify_page",
        "click",
        "type",
        "select",
        "scroll",
        "press_key",
        "wait_for",
        "extract",
    },
    "weather": {
        "resolve_location",
        "weather_query",
        "query",
        "get_weather",
        "return_weather",
        "verify_weather",
    },
    "desktop": {
        "open_app",
        "launch_app",
        "close_window",
        "focus_window",
        "window_control",
        "media_control",
    },
    "terminal": {
        "execute",
        "run_command",
    },
    "files": {
        "read_file",
        "write_file",
        "list_files",
        "delete_file",
    },
    "system": {
        "chat_response",
        "acknowledgement",
        "system_status",
    },
    "generic": {
        "execute",
        "query",
        "action",
    },
}

# Operations that require specific inputs
OPERATION_REQUIRED_INPUTS: Dict[str, List[str]] = {
    # whatsapp: send_message requires contact and message
    "whatsapp:send_message": ["contact", "message"],
    "whatsapp:whatsapp_send": ["contact", "message"],
    "whatsapp:compose_message": ["message"],
    "whatsapp:open_conversation": ["contact"],
    "whatsapp:search_contact": ["contact"],
    # spotify: search requires query
    "spotify:search": ["query"],
    "spotify:spotify_search": ["query"],
    # browser: search requires query; search_buses requires origin, destination
    "browser:search": ["query"],
    "browser:browser_search": ["query"],
    "browser:navigate": ["url"],
    "browser:open_url": ["url"],
    "browser:search_buses": ["origin", "destination"],
    # weather: weather_query requires location
    "weather:weather_query": ["location"],
    "weather:query": ["location"],
    "weather:get_weather": ["location"],
}


class TaskGraphValidator:
    """
    Authoritative validator for Phase C TaskGraph proposals.
    Validates structural, semantic, resource, and safety invariants.
    """

    def __init__(
        self,
        capability_registry: Optional[Any] = None,
        tool_registry: Optional[Any] = None,
    ):
        self.capability_registry = capability_registry
        self.tool_registry = tool_registry

    @classmethod
    def validate(cls, graph: TaskGraphContract) -> None:
        """Convenience class method to validate a TaskGraphContract."""
        cls().validate_graph(graph)

    @classmethod
    def validate_raw_plan(cls, raw: Any) -> Dict[str, Any]:
        """Convenience class method to validate raw plan dict or json string."""
        inst = cls()
        if isinstance(raw, str):
            data = inst.validate_raw_json(raw)
        elif isinstance(raw, dict):
            data = raw
        else:
            raise PlanValidationError(f"Expected dict or JSON string, got {type(raw).__name__}")

        if "tasks" not in data or not isinstance(data.get("tasks"), list):
            raise PlanValidationError("Plan must be a dict containing a 'tasks' list")

        for t in data["tasks"]:
            wf = str(t.get("workflow_type", "")).lower()
            if not inst._is_valid_workflow_type(wf):
                raise PlanValidationError(f"Unknown workflow_type: '{wf}'")
            op = str(t.get("operation", "")).lower()
            if not inst._is_valid_operation(wf, op):
                raise PlanValidationError(f"Unapproved operation: '{op}' for workflow '{wf}'")

        return data

    def _is_valid_workflow_type(self, wf: str) -> bool:
        valid_wf_values = {w.value for w in WorkflowType}
        return str(wf).lower() in valid_wf_values

    def _is_valid_operation(self, wf: str, op: str) -> bool:
        allowed_ops = ALLOWED_OPERATIONS.get(str(wf).lower(), set())
        if str(op).lower() in allowed_ops:
            return True
        if self.tool_registry and hasattr(self.tool_registry, "contains"):
            return self.tool_registry.contains(op)
        return False

    def validate_raw_json(self, raw_json_str: str) -> Dict[str, Any]:
        """
        Layer A: Validates that the input is well-formed JSON object.
        Raises PlanValidationError on malformed JSON.
        """
        if not raw_json_str or not raw_json_str.strip():
            raise PlanValidationError("Empty JSON plan received")

        text = raw_json_str.strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise PlanValidationError(f"Invalid JSON syntax: {exc}") from exc

        if not isinstance(data, dict):
            raise PlanValidationError(f"Expected top-level JSON object, got {type(data).__name__}")

        if "tasks" not in data or not isinstance(data["tasks"], list):
            raise PlanValidationError("JSON plan must contain a 'tasks' list")

        if len(data["tasks"]) == 0:
            raise PlanValidationError("Plan must contain at least one task")

        return data

    def validate_graph(self, graph: TaskGraphContract) -> None:
        """
        Comprehensive validation of a TaskGraphContract across all layers (B to K).
        Raises PlanValidationError if any invariant is violated.
        """
        errors: List[str] = []

        if not graph.tasks:
            raise PlanValidationError("TaskGraph contains no tasks")

        task_ids: Set[str] = set()
        dep_graph: Dict[str, Set[str]] = {}

        # ------------------------------------------------------------------
        # Layer B: Task ID Uniqueness
        # ------------------------------------------------------------------
        for idx, task in enumerate(graph.tasks):
            if not task.task_id or not task.task_id.strip():
                errors.append(f"Task at index {idx} has an empty task_id")
                continue

            tid = task.task_id.strip()
            if tid in task_ids:
                errors.append(f"Duplicate task_id detected: '{tid}'")
            task_ids.add(tid)
            dep_graph[tid] = set()

        if errors:
            raise PlanValidationError(f"Task ID errors: {'; '.join(errors)}", errors=errors)

        # ------------------------------------------------------------------
        # Layer C & D: Dependency Existence & Cycle Detection
        # ------------------------------------------------------------------
        for task in graph.tasks:
            for dep in task.dependencies:
                dep_id = dep.task_id.strip() if hasattr(dep, "task_id") else str(dep).strip()
                if dep_id == task.task_id:
                    errors.append(f"Task '{task.task_id}' cannot depend on itself (self-cycle)")
                elif dep_id not in task_ids:
                    errors.append(f"Task '{task.task_id}' references non-existent dependency: '{dep_id}'")
                else:
                    dep_graph[task.task_id].add(dep_id)

        # Cycle detection via depth-first search
        cycle = self._detect_cycles(dep_graph)
        if cycle:
            errors.append(f"Cyclic dependency detected: {' -> '.join(cycle)}")

        if errors:
            raise PlanValidationError(f"Dependency errors: {'; '.join(errors)}", errors=errors)

        # ------------------------------------------------------------------
        # Layer E & F: Workflow Type & Operation Validation
        # ------------------------------------------------------------------
        for task in graph.tasks:
            wf_val = task.workflow_type.value if hasattr(task.workflow_type, "value") else str(task.workflow_type).lower()
            valid_wf_values = {w.value for w in WorkflowType}
            if wf_val not in valid_wf_values:
                errors.append(f"Task '{task.task_id}' has unknown workflow_type: '{wf_val}'")
                continue

            op = task.operation.strip().lower()
            if not op:
                errors.append(f"Task '{task.task_id}' has empty operation")
                continue

            allowed_ops = ALLOWED_OPERATIONS.get(wf_val, set())
            if op not in allowed_ops:
                # Also check tool registry or capability registry if available
                is_known = False
                if self.tool_registry and hasattr(self.tool_registry, "contains"):
                    is_known = self.tool_registry.contains(op)
                if not is_known:
                    errors.append(f"Task '{task.task_id}' has unsupported operation '{op}' for workflow '{wf_val}'")

            # ------------------------------------------------------------------
            # Layer G: Required Input Validation
            # ------------------------------------------------------------------
            op_key = f"{wf_val}:{op}"
            req_inputs = OPERATION_REQUIRED_INPUTS.get(op_key, [])
            for req_in in req_inputs:
                val = task.inputs.get(req_in)
                # Allow empty if operation is explicitly resolving or prompting for that input
                if val is None or str(val).strip() == "":
                    # If this task itself is resolving the input or is waiting for user, it's acceptable
                    if not op.startswith("resolve_") and not op.startswith("ask_"):
                        errors.append(
                            f"Task '{task.task_id}' ({op_key}) missing required input '{req_in}'"
                        )

            # ------------------------------------------------------------------
            # Layer H: Resource Validation
            # ------------------------------------------------------------------
            for res in task.required_resources:
                norm_res = str(res).strip().upper()
                if norm_res not in VALID_RESOURCES:
                    errors.append(f"Task '{task.task_id}' requests unknown resource: '{res}'")

            # ------------------------------------------------------------------
            # Layer I & J: Completion Criteria & Verification Policy Validation
            # ------------------------------------------------------------------
            if not isinstance(task.completion_criteria, dict):
                errors.append(f"Task '{task.task_id}' completion_criteria must be a dictionary")
            if not isinstance(task.verification_policy, dict):
                errors.append(f"Task '{task.task_id}' verification_policy must be a dictionary")

            # ------------------------------------------------------------------
            # Layer K: Safety / Permission Validation
            # ------------------------------------------------------------------
            # Guard against forbidden LLM outputs: LLM must NEVER output an assigned worker agent_id
            if task.assigned_agent is not None:
                errors.append(f"Task '{task.task_id}' illegally specifies assigned_agent='{task.assigned_agent}'. Agent assignment is restricted to TaskScheduler.")

        if errors:
            raise PlanValidationError(f"Plan validation failed: {'; '.join(errors)}", errors=errors)

    def _detect_cycles(self, dep_graph: Dict[str, Set[str]]) -> Optional[List[str]]:
        """
        DFS cycle detection. dep_graph maps task_id -> set of prerequisite task_ids.
        Edge in execution order is prerequisite -> task.
        """
        # Invert to follow execution direction: prereq -> dependents
        exec_graph: Dict[str, Set[str]] = {tid: set() for tid in dep_graph}
        for tid, prereqs in dep_graph.items():
            for pid in prereqs:
                if pid in exec_graph:
                    exec_graph[pid].add(tid)

        visited: Dict[str, int] = {tid: 0 for tid in exec_graph}  # 0=unvisited, 1=visiting, 2=visited

        def dfs(node: str, path: List[str]) -> Optional[List[str]]:
            visited[node] = 1
            path.append(node)

            for neighbor in exec_graph.get(node, set()):
                if visited.get(neighbor) == 1:
                    cycle_start = path.index(neighbor)
                    return path[cycle_start:] + [neighbor]
                if visited.get(neighbor) == 0:
                    result = dfs(neighbor, path)
                    if result:
                        return result

            visited[node] = 2
            path.pop()
            return None

        for n in exec_graph:
            if visited[n] == 0:
                cycle = dfs(n, [])
                if cycle:
                    return cycle

        return None
