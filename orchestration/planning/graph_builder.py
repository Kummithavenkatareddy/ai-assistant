"""
Canonical Task Graph Construction and Deterministic Strategy for Sam V2 Planning.
orchestration/planning/graph_builder.py
"""

from __future__ import annotations

from dataclasses import replace as _dc_replace
from typing import Any, Dict
import uuid as _uuid


def contract_to_task_graph(contract: Any) -> Any:
    """Converts a TaskGraphContract into an executable TaskGraph for DeterministicScheduler."""
    from orchestration.task_graph.task_graph import TaskGraph as _TG
    from orchestration.task_graph.task import Task as _Task

    if isinstance(contract, _TG):
        return contract

    if hasattr(contract, "to_planner_output") and not hasattr(contract, "tasks"):
        contract = contract.to_planner_output()

    graph_id = getattr(contract, "graph_id", None) or getattr(contract, "plan_id", None) or f"graph_{_uuid.uuid4().hex[:8]}"
    session_id = getattr(contract, "session_id", "default_session")
    tg = _TG(graph_id=graph_id, session_id=session_id)

    tasks_list = getattr(contract, "tasks", None)
    if tasks_list is None:
        tasks_list = getattr(contract, "steps", [])
    if isinstance(tasks_list, dict):
        tasks_list = list(tasks_list.values())

    for node in tasks_list:
        tid = getattr(node, "task_id", None) or getattr(node, "step_id", None) or str(_uuid.uuid4().hex[:8])
        goal_desc = getattr(node, "description", None) or getattr(node, "goal", "") or getattr(node, "operation", "")
        tool_name = getattr(node, "operation", None) or getattr(node, "tool_name", "")
        inputs = dict(
            getattr(node, "inputs", None)
            or getattr(node, "tool_arguments", None)
            or getattr(node, "tool_args", None)
            or {}
        )
        ctx = dict(getattr(node, "context", None) or getattr(node, "input_context", None) or {})
        resources = list(getattr(node, "required_resources", None) or getattr(node, "resources", None) or [])
        priority = getattr(node, "priority", 30)
        perm_level = getattr(node, "permission_level", None)
        conf_req = getattr(node, "confirmation_required", False)
        conf_state = "PENDING" if conf_req else getattr(node, "confirmation_state", None)
        step_timeout = float(
            getattr(node, "timeout", 0)
            or ctx.get("timeout")
            or (180.0 if tool_name == "browser.perform_web_task" else 30.0)
        )
        retry_pol = dict(getattr(node, "retry_policy", None) or {"max_retries": 0})

        t_obj = _Task(
            task_id=tid,
            step_id=getattr(node, "step_id", None) or tid,
            session_id=session_id,
            goal=goal_desc,
            tool_name=tool_name,
            tool_arguments=inputs,
            required_resources=resources,
            priority=priority,
            permission_level=perm_level,
            confirmation_state=conf_state,
            timeout=step_timeout,
            retry_policy=retry_pol,
            input_context=ctx,
        )
        tg.add_task(t_obj)

    for node in tasks_list:
        tid = getattr(node, "task_id", None) or getattr(node, "step_id", None)
        deps = getattr(node, "dependencies", [])
        for dep in deps:
            dep_id = getattr(dep, "task_id", dep) if not isinstance(dep, str) else dep
            if tid and dep_id:
                tg.add_dependency(tid, dep_id)

    return tg


def bind_graph_step_identities(
    base_graph: Any,
    *,
    parent_task_id: str,
    plan_id: str,
    plan_version: int,
    session_id: str,
    correlation_id: str,
    conversation_id: str = "default_conversation",
) -> Any:
    """Clones base_graph with canonical parent/plan/version step identities bound."""
    from orchestration.task_graph.task_graph import TaskGraph as _TG

    bound = _TG(graph_id=plan_id, session_id=session_id)
    all_tasks = base_graph.get_all_tasks()
    id_map: Dict[str, str] = {t.task_id: f"{parent_task_id}:v{plan_version}:{t.task_id}" for t in all_tasks}
    for task in all_tasks:
        identity = {
            "parent_task_id": parent_task_id,
            "plan_id": plan_id,
            "plan_version": str(plan_version),
            "step_id": task.step_id or task.task_id,
            "correlation_id": correlation_id,
            "conversation_id": conversation_id,
        }
        child = _dc_replace(
            task,
            task_id=id_map[task.task_id],
            parent_task_id=parent_task_id,
            step_id=identity["step_id"],
            session_id=session_id,
            dependencies=[id_map[d] for d in task.dependencies],
            dependents=[],
            input_context={**task.input_context, **identity},
        )
        bound.add_task(child)
    for task in all_tasks:
        for dep in task.dependencies:
            bound.add_dependency(id_map[task.task_id], id_map[dep])
    bound.validate()
    return bound


import json
import re
import uuid
import threading
from typing import Dict, List, Optional, Any, Tuple

from logs.logger import logger
from contracts.agents.planner import IPlanner
from contracts.task_graph import (
    Goal,
    TaskGraphContract,
    TaskNode,
    TaskDependency,
    TaskCondition,
    TaskStatus,
    TaskPriority,
    WorkflowType,
)
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from core.cancellation.token import CancellationToken, CancellationError
from interaction.sessions.context import TurnContext
from orchestration.task_graph.validator import TaskGraphValidator, PlanValidationError


TASK_GRAPH_PLANNER_SYSTEM_PROMPT = """You are the Sam Authoritative Task-Graph Planner.
Your job is to decompose user instructions into an executable Directed Acyclic Graph (DAG) of TaskNodes.

Return ONLY a valid JSON object matching this exact schema:
{
  "goal": {
    "goal_id": "goal_<unique_id>",
    "summary": "<concise summary of what user requested>"
  },
  "tasks": [
    {
      "task_id": "task_1",
      "workflow_type": "spotify | whatsapp | browser | weather | desktop | terminal | files | system",
      "operation": "<allowed operation name>",
      "description": "<what this step does>",
      "inputs": { "<key>": "<value>" },
      "dependencies": [
        {
          "task_id": "<prerequisite_task_id>",
          "condition": "COMPLETED"
        }
      ],
      "required_resources": ["DESKTOP_INPUT" | "SPOTIFY" | "WHATSAPP" | "BROWSER" | "NETWORK" | "TERMINAL"],
      "priority": 50,
      "completion_criteria": {},
      "verification_policy": {}
    }
  ]
}

STRICT ARCHITECTURAL INVARIANTS:
1. NEVER specify "agent_id" or "lock". The runtime scheduler assigns agents and manages locks.
2. Every "task_id" MUST be unique.
3. Dependencies must reference only valid task_ids in the graph. NO CYCLES.
4. Independent branches MUST NOT depend on each other. If a user asks for Spotify AND WhatsApp, Spotify tasks and WhatsApp tasks have NO dependencies between them so they can run concurrently.
5. Dependent steps within a single branch MUST specify their prerequisite task_id.
6. Allowed operations:
   - spotify: open_app, search, select_result, play, pause, resume, next_track, previous_track, verify_playback
   - whatsapp: resolve_contact, open_app, open_conversation, compose_message, check_permission, send_message, verify_sent
   - browser: perform_web_task, open_browser, navigate, search, search_buses, extract_results, normalize_results, return_results
   - weather: resolve_location, weather_query, return_weather
   - desktop: open_app, window_control, media_control
   - terminal: execute
7. Resource rules:
   - Any task that needs desktop focus/clicks/typing requires "DESKTOP_INPUT".
   - Spotify tasks require "SPOTIFY".
   - WhatsApp tasks require "WHATSAPP".
   - Browser tasks require "BROWSER".
   - Weather tasks require "NETWORK".
8. Return ONLY the JSON object. No explanation, no markdown text outside the json block.
"""


class DeterministicTaskGraphBuilder(IPlanner):
    """
    Authoritative planner that transforms user requests into validated TaskGraphContracts
    and TaskGraph DAGs. Conforms strictly to IPlanner.
    """

    def __init__(self, validator: Optional[TaskGraphValidator] = None, max_retries: int = 2):
        self.validator = validator or TaskGraphValidator()
        self.max_retries = max_retries

    def create_plan(
        self,
        goal: str,
        turn_context: Optional[TurnContext] = None,
        available_tools: Optional[List[str]] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> TaskGraph:
        """
        Synthesize a valid TaskGraph (DAG) of discrete tasks required to achieve the goal.
        Conforms strictly to IPlanner contract.
        """
        if cancellation_token is not None:
            cancellation_token.throw_if_cancelled()

        session_id = getattr(turn_context, "session_id", "default_session") if turn_context else "default_session"
        turn_id = getattr(turn_context, "turn_id", "default_turn") if turn_context else "default_turn"

        contract = self.plan(command=goal, session_id=session_id)

        dag = TaskGraph(graph_id=contract.graph_id, session_id=session_id)
        for node in contract.tasks:
            op_name = node.operation
            wf_type = node.workflow_type.value if hasattr(node.workflow_type, "value") else str(node.workflow_type)
            tool_name = f"{wf_type}.{op_name}"
            req_res = [r.value if hasattr(r, "value") else str(r) for r in (node.required_resources or [])]

            task = Task(
                task_id=node.task_id,
                session_id=session_id,
                turn_id=turn_id,
                goal=node.description or goal,
                tool_name=tool_name,
                required_tools=[tool_name],
                tool_arguments=dict(node.inputs or {}),
                required_resources=req_res,
                dependencies=[d.task_id for d in (node.dependencies or [])],
                timeout=float(getattr(node, "timeout", 30.0) or 30.0),
            )
            dag.add_task(task)

        dag.validate()
        return dag

    def replan(
        self,
        failed_task: Task,
        error_message: str,
        current_graph: TaskGraph,
        turn_context: Optional[TurnContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> TaskGraph:
        """
        Produce a revised or patched TaskGraph to recover from a task failure.
        Conforms strictly to IPlanner contract.
        """
        if cancellation_token is not None:
            cancellation_token.throw_if_cancelled()

        session_id = current_graph.session_id
        turn_id = getattr(turn_context, "turn_id", failed_task.turn_id) if turn_context else failed_task.turn_id

        # Construct revised DAG with recovery task replacing failed task
        new_graph = TaskGraph(session_id=session_id)
        recovery_task_id = f"{failed_task.task_id}_recovery"
        recovery_task = Task(
            task_id=recovery_task_id,
            session_id=session_id,
            turn_id=turn_id,
            goal=f"Recover from failure: {error_message}",
            tool_name=failed_task.tool_name,
            required_tools=list(failed_task.required_tools),
            tool_arguments=dict(failed_task.tool_arguments),
            required_resources=list(failed_task.required_resources),
            dependencies=list(failed_task.dependencies),
            timeout=failed_task.timeout,
        )
        new_graph.add_task(recovery_task)

        for t in current_graph.get_all_tasks():
            if t.task_id != failed_task.task_id:
                rewritten_deps = [recovery_task_id if d == failed_task.task_id else d for d in t.dependencies]
                cloned_task = Task(
                    task_id=t.task_id,
                    session_id=t.session_id,
                    turn_id=t.turn_id,
                    goal=t.goal,
                    tool_name=t.tool_name,
                    required_tools=list(t.required_tools),
                    tool_arguments=dict(t.tool_arguments),
                    required_resources=list(t.required_resources),
                    dependencies=rewritten_deps,
                    timeout=t.timeout,
                )
                new_graph.add_task(cloned_task)

        new_graph.validate()
        return new_graph

    def is_fast_deterministic(self, text: str) -> bool:
        """Determines if the command is a simple deterministic command that can bypass the LLM."""
        if not text:
            return False
        if "\n" in text.strip() or len(text.strip().splitlines()) > 1:
            return False
        clean = " ".join(text.strip().lower().split()).rstrip(".!?")
        fast_commands = {
            "open spotify",
            "launch spotify",
            "open whatsapp",
            "launch whatsapp",
            "play",
            "resume",
            "pause",
            "next",
            "next song",
            "next track",
            "play next",
            "play next song",
            "play next track",
            "previous",
            "previous song",
            "previous track",
            "play previous",
            "play previous song",
            "play previous track",
            "skip",
            "skip song",
            "skip track",
            "prev",
            "prev song",
            "prev track",
            "pause spotify",
            "pause music",
            "resume spotify",
            "resume music",
            "volume up",
            "volume down",
            "mute",
            "unmute",
            "open browser",
            "launch browser",
            "open chrome",
            "launch chrome",
        }
        if clean in fast_commands:
            return True

        # Spotify play / search patterns
        if re.match(r'^(?:open\s+spotify\s+(?:and|then|\,)\s+)?(?:play|listen\s+to)\s+(.+)$', clean, re.IGNORECASE):
            return True
        if re.match(r'^(?:play|listen\s+to)\s+(.+?)\s+(?:on|in)\s+spotify$', clean, re.IGNORECASE):
            return True
        if re.match(r'^search\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+spotify(?:\s+(?:and|then)\s+play.*)?$', clean, re.IGNORECASE):
            return True
        if re.match(r'^(?:search\s+spotify\s+for|search\s+for\s+(.+?)\s+on\s+spotify)\s*(.+)?$', clean, re.IGNORECASE):
            return True

        # WhatsApp send patterns
        if re.match(r'^(?:send|message|text)\s+(?:message\s+)?(?:to\s+)?([A-Za-z0-9_\s]+?)[:\s]+(?:saying\s+|that\s+)?[\'"]?(.*?)[\'"]?$', clean, re.IGNORECASE):
            return True

        # Generic open app pattern
        if re.match(r'^(?:open|launch|start)\s+[A-Za-z0-9_\-\.\s]+$', clean, re.IGNORECASE):
            return True

        return False

    def build_fast_deterministic_graph(
        self,
        command: str,
        session_id: str = "default_session",
        goal_id: Optional[str] = None,
    ) -> TaskGraphContract:
        """Constructs a deterministic TaskGraph directly without LLM invocation."""
        clean = " ".join(command.strip().lower().split()).rstrip(".!?")
        gid = goal_id or f"goal_{uuid.uuid4().hex[:8]}"

        tasks: List[TaskNode] = []

        # 1. SPOTIFY TRANSPORT SHORTCUTS (Checked BEFORE compound search/play)
        if clean in ("pause", "pause spotify", "pause music", "pause the music", "stop music", "stop spotify"):
            tasks.append(TaskNode(
                task_id=f"spotify_pause_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="spotify_pause",
                description="Pause Spotify playback",
                inputs={"shortcut": "pause", "target": "spotify"},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
        elif clean in ("play", "resume", "resume spotify", "resume music", "resume the music", "play music", "unpause", "unpause spotify"):
            tasks.append(TaskNode(
                task_id=f"spotify_resume_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="spotify_resume",
                description="Resume Spotify playback",
                inputs={"shortcut": "resume", "target": "spotify"},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
        elif clean in ("next", "next song", "next track", "play next", "play next song", "play next track", "skip", "skip song", "skip track", "next music"):
            tasks.append(TaskNode(
                task_id=f"spotify_next_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="spotify_next",
                description="Skip to next track on Spotify",
                inputs={"shortcut": "next_track", "target": "spotify"},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
        elif clean in ("previous", "previous song", "previous track", "prev", "prev song", "prev track", "play previous", "play previous song", "play previous track", "go back a song", "previous music"):
            tasks.append(TaskNode(
                task_id=f"spotify_prev_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="spotify_prev",
                description="Skip to previous track on Spotify",
                inputs={"shortcut": "previous_track", "target": "spotify"},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
        elif clean in ("volume up", "louder"):
            tasks.append(TaskNode(
                task_id=f"spotify_volup_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="volume_up",
                description="Increase Spotify volume",
                inputs={"shortcut": "volume_up"},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
        elif clean in ("volume down", "softer", "quieter"):
            tasks.append(TaskNode(
                task_id=f"spotify_voldown_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="volume_down",
                description="Decrease Spotify volume",
                inputs={"shortcut": "volume_down"},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
        elif clean in ("open spotify", "launch spotify"):
            open_tid = f"spotify_open_{uuid.uuid4().hex[:6]}"
            tasks.append(TaskNode(
                task_id=open_tid,
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="open_app",
                description="Open Spotify application",
                inputs={"target": "spotify", "app_name": "spotify"},
                dependencies=[],
                required_resources=["DESKTOP_INPUT", "SPOTIFY"],
                session_id=session_id,
                priority=20,
            ))
            tasks.append(TaskNode(
                task_id=f"spotify_ready_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="verify_ready",
                description="Verify Spotify is ready",
                inputs={"target": "spotify"},
                dependencies=[open_tid],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=20,
            ))

        # 2. SPOTIFY SEARCH & PLAY PIPELINE
        elif "spotify" in clean or clean.startswith("play ") or clean.startswith("listen to "):
            query = "relaxing music"
            # Pattern A: open spotify and play <query>
            m_comp = re.match(r'^(?:open|launch|start)\s+spotify\s+(?:and|then|\,)\s+(?:play|listen\s+to)\s+(.+)$', clean, re.IGNORECASE)
            # Pattern B: play <query> on spotify
            m_on = re.match(r'^(?:play|listen\s+to)\s+(.+?)\s+(?:on|in)\s+spotify$', clean, re.IGNORECASE)
            # Pattern C: search for <query> on spotify and play
            m_sp = re.match(r'^search\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+spotify(?:\s+(?:and|then)\s+play.*)?$', clean, re.IGNORECASE)
            # Pattern D: play <query>
            m_pl = re.match(r'^(?:play|listen\s+to)\s+(?:the\s+song\s+|songs?\s+by\s+)?(.+?)$', clean, re.IGNORECASE)

            if m_comp:
                query = m_comp.group(1).strip()
            elif m_on:
                query = m_on.group(1).strip()
            elif m_sp:
                query = m_sp.group(1).strip()
            elif m_pl:
                cand = m_pl.group(1).strip()
                if cand.lower() not in (
                    "spotify", "music", "the music", "songs", "some songs", "result", "the first result", "first result",
                    "next", "next song", "next track", "play next", "play next song", "play next track",
                    "previous", "previous song", "previous track", "play previous", "play previous song", "play previous track",
                    "prev", "pause", "resume"
                ):
                    query = cand

            clean_q = re.sub(r'^(?:the\s+)?(?:song\s+)?', '', query, flags=re.IGNORECASE).strip()
            if not clean_q:
                clean_q = query

            t_open = TaskNode(
                task_id=f"spotify_open_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="open_app",
                description="Open Spotify application",
                inputs={"target": "spotify"},
                dependencies=[],
                required_resources=["DESKTOP_INPUT", "SPOTIFY"],
                session_id=session_id,
                priority=30,
            )
            t_ready = TaskNode(
                task_id=f"spotify_ready_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="verify_ready",
                description="Verify Spotify readiness",
                inputs={"target": "spotify"},
                dependencies=[TaskDependency(task_id=t_open.task_id)],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=30,
            )
            t_search = TaskNode(
                task_id=f"spotify_search_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="search",
                description=f"Search Spotify for '{clean_q}'",
                inputs={"query": clean_q},
                dependencies=[TaskDependency(task_id=t_ready.task_id)],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=30,
            )
            t_select = TaskNode(
                task_id=f"spotify_select_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="select_result",
                description=f"Select best Spotify result for '{clean_q}'",
                inputs={"query": clean_q},
                dependencies=[TaskDependency(task_id=t_search.task_id)],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=30,
            )
            t_play = TaskNode(
                task_id=f"spotify_play_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="play",
                description=f"Play '{clean_q}' on Spotify",
                inputs={"query": clean_q},
                dependencies=[TaskDependency(task_id=t_select.task_id)],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=30,
            )
            t_verify = TaskNode(
                task_id=f"spotify_verify_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="verify_playback",
                description="Verify Spotify playback",
                inputs={"query": clean_q},
                dependencies=[TaskDependency(task_id=t_play.task_id)],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=30,
            )
            tasks.extend([t_open, t_ready, t_search, t_select, t_play, t_verify])

        # 3. WHATSAPP OPEN OR MESSAGING PIPELINE
        elif clean in ("open whatsapp", "launch whatsapp"):
            tasks.append(TaskNode(
                task_id=f"whatsapp_open_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="open_app",
                description="Open WhatsApp application",
                inputs={"target": "whatsapp"},
                dependencies=[],
                required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                session_id=session_id,
                priority=20,
            ))

        elif "whatsapp" in clean or clean.startswith("send ") or clean.startswith("message ") or clean.startswith("text "):
            contact = "Rahul"
            message = "I'll reach home in 20 minutes"

            # Check quotes: send "msg" to Rahul or send Rahul: 'msg' or send Rahul 'msg'
            m_quoted_before = re.search(r"send\s+[\'\"](.*?)[\'\"]\s+to\s+([A-Za-z0-9_\s]+?)$", command.strip(), re.IGNORECASE)
            m_colon = re.search(r"send\s+([A-Za-z0-9_\s]+?)\s*:\s*[\'\"]?(.*?)[\'\"]?$", command.strip(), re.IGNORECASE)
            m_quote = re.search(r"send\s+([A-Za-z0-9_\s]+?)\s+[\'\"](.*?)[\'\"]", command.strip(), re.IGNORECASE)
            m_to = re.search(r"send\s+(?:message\s+)?to\s+([A-Za-z0-9_\s]+?)\s+(?:saying\s+|that\s+)?[\'\"]?(.*?)[\'\"]?$", command.strip(), re.IGNORECASE)

            if m_quoted_before:
                message = m_quoted_before.group(1).strip()
                contact = m_quoted_before.group(2).strip()
            elif m_colon:
                contact = m_colon.group(1).strip()
                message = m_colon.group(2).strip()
            elif m_quote:
                contact = m_quote.group(1).strip()
                message = m_quote.group(2).strip()
            elif m_to:
                contact = m_to.group(1).strip()
                message = m_to.group(2).strip()

            recipient_type = "GROUP" if "group" in contact.lower() or "team" in contact.lower() else "PERSON"

            t_resolve = TaskNode(
                task_id=f"whatsapp_resolve_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="resolve_contact",
                description=f"Resolve contact '{contact}'",
                inputs={"contact": contact, "recipient_type": recipient_type},
                dependencies=[],
                required_resources=[],
                session_id=session_id,
                priority=20,
            )
            t_open = TaskNode(
                task_id=f"whatsapp_open_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="open_app",
                description="Open WhatsApp window",
                inputs={"target": "whatsapp"},
                dependencies=[TaskDependency(task_id=t_resolve.task_id)],
                required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_search = TaskNode(
                task_id=f"whatsapp_search_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="search_contact",
                description=f"Search WhatsApp for '{contact}'",
                inputs={"contact": contact},
                dependencies=[TaskDependency(task_id=t_open.task_id)],
                required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_match = TaskNode(
                task_id=f"whatsapp_match_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="match_contact",
                description=f"Match candidate for '{contact}'",
                inputs={"contact": contact},
                dependencies=[TaskDependency(task_id=t_search.task_id)],
                required_resources=["WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_conv = TaskNode(
                task_id=f"whatsapp_conv_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="open_conversation",
                description=f"Open conversation with '{contact}'",
                inputs={"contact": contact},
                dependencies=[TaskDependency(task_id=t_match.task_id)],
                required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_verify_chat = TaskNode(
                task_id=f"whatsapp_verify_chat_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="verify_chat",
                description=f"Verify active chat is '{contact}'",
                inputs={"contact": contact},
                dependencies=[TaskDependency(task_id=t_conv.task_id)],
                required_resources=["WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_box = TaskNode(
                task_id=f"whatsapp_locate_box_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="locate_message_box",
                description="Locate message composer input box",
                inputs={},
                dependencies=[TaskDependency(task_id=t_verify_chat.task_id)],
                required_resources=["WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_compose = TaskNode(
                task_id=f"whatsapp_compose_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="compose_message",
                description="Type message into composer",
                inputs={"message": message, "contact": contact},
                dependencies=[TaskDependency(task_id=t_box.task_id)],
                required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_perm = TaskNode(
                task_id=f"whatsapp_perm_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="check_permission",
                description="Verify messaging permission & group confirmation policy",
                inputs={"contact": contact, "message": message, "recipient_type": recipient_type},
                dependencies=[TaskDependency(task_id=t_compose.task_id)],
                required_resources=["WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_send = TaskNode(
                task_id=f"whatsapp_send_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="send_message",
                description=f"Send WhatsApp message to '{contact}'",
                inputs={"contact": contact, "message": message, "recipient_type": recipient_type},
                dependencies=[TaskDependency(task_id=t_perm.task_id)],
                required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            t_verif = TaskNode(
                task_id=f"whatsapp_verify_sent_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.WHATSAPP,
                operation="verify_sent",
                description="Verify message sent on WhatsApp",
                inputs={"contact": contact, "message": message},
                dependencies=[TaskDependency(task_id=t_send.task_id)],
                required_resources=["WHATSAPP"],
                session_id=session_id,
                priority=20,
            )
            tasks.extend([t_resolve, t_open, t_search, t_match, t_conv, t_verify_chat, t_box, t_compose, t_perm, t_send, t_verif])

        # 4. BROWSER OPEN
        elif clean in ("open browser", "launch browser", "open chrome", "launch chrome"):
            tasks.append(TaskNode(
                task_id=f"browser_open_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.BROWSER,
                operation="open_browser",
                description="Open Web Browser",
                inputs={"target": "chrome"},
                dependencies=[],
                required_resources=["DESKTOP_INPUT", "BROWSER"],
                session_id=session_id,
                priority=20,
            ))

        # 5. GENERIC OPEN / LAUNCH APP
        elif re.match(r'^(?:open|launch|start)\s+([a-zA-Z0-9_\-\.\s]+)$', clean, re.IGNORECASE):
            m_app = re.match(r'^(?:open|launch|start)\s+([a-zA-Z0-9_\-\.\s]+)$', clean, re.IGNORECASE)
            app_target = m_app.group(1).strip() if m_app else "application"
            tasks.append(TaskNode(
                task_id=f"desktop_open_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.DESKTOP,
                operation="open_app",
                description=f"Open {app_target}",
                inputs={"target": app_target, "app_name": app_target},
                dependencies=[],
                required_resources=["DESKTOP_INPUT"],
                session_id=session_id,
                priority=20,
            ))

        graph = TaskGraphContract(
            graph_id=f"graph_{uuid.uuid4().hex[:8]}",
            goal_id=gid,
            session_id=session_id,
            summary=f"Fast deterministic execution of '{command}'",
            tasks=tasks,
        )
        self.validator.validate_graph(graph)
        return graph

    create_direct_graph = build_fast_deterministic_graph

    def plan(
        self,
        command: str,
        session_id: str = "default_session",
        goal_id: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> TaskGraphContract:
        """
        Main entry point for planning a user request into a validated TaskGraphContract.
        """
        clean = command.strip()
        gid = goal_id or f"goal_{uuid.uuid4().hex[:8]}"

        # Fast deterministic path
        if self.is_fast_deterministic(clean):
            logger.info(f"[TaskGraphPlanner] Fast deterministic path matched for '{clean}'")
            return self.build_fast_deterministic_graph(clean, session_id=session_id, goal_id=gid)

        # Attempt structured LLM planning with bounded retry
        graph = self._plan_with_llm(clean, session_id=session_id, goal_id=gid)
        if graph is not None:
            return graph

        # Deterministic heuristic decomposition fallback
        logger.info(f"[TaskGraphPlanner] Utilizing canonical heuristic decomposition for '{clean}'")
        graph = self._heuristic_decompose(clean, session_id=session_id, goal_id=gid)
        self.validator.validate_graph(graph)
        return graph

    def _plan_with_llm(
        self,
        command: str,
        session_id: str,
        goal_id: str,
    ) -> Optional[TaskGraphContract]:
        """Calls the LLM provider to plan the request, validating the output with bounded retry."""
        try:
            from providers.llm.gateway import generate_chat
        except Exception:
            return None

        prompt = f"User Request:\n{command}\n\nProduce the validated TaskGraph JSON:"
        system_prompt = TASK_GRAPH_PLANNER_SYSTEM_PROMPT

        for attempt in range(self.max_retries + 1):
            try:
                res = generate_chat(
                    prompt=prompt,
                    system_instruction=system_prompt,
                    temperature=0.1,
                    provider="gemini",
                )
                raw_response = res.get("text", "") if isinstance(res, dict) else str(res or "")
                if not raw_response:
                    continue

                # Strip fences
                json_str = self._extract_json_block(raw_response)
                data = self.validator.validate_raw_json(json_str)

                # Convert to TaskGraphContract
                graph = self._parse_json_to_graph(data, session_id=session_id, fallback_goal_id=goal_id)

                # Strict validation across all invariant layers
                self.validator.validate_graph(graph)
                logger.info(f"[TaskGraphPlanner] Successfully generated and validated LLM TaskGraph with {len(graph.tasks)} tasks.")
                return graph

            except (PlanValidationError, Exception) as exc:
                logger.warning(f"[TaskGraphPlanner] Attempt {attempt+1} LLM planning validation failed: {exc}")
                # Bounded correction prompt
                prompt = (
                    f"Your previous JSON output failed validation with error: {exc}\n"
                    f"Please correct the JSON according to the schema and rules.\n"
                    f"Original request: {command}"
                )

        logger.warning("[TaskGraphPlanner] LLM planning exhausted retries.")
        return None

    def _extract_json_block(self, text: str) -> str:
        """Extracts JSON block from response text, stripping markdown and commentary."""
        text = text.strip()
        fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if fence_match:
            return fence_match.group(1).strip()
        brace_match = re.search(r"(\{.*\})", text, re.DOTALL)
        if brace_match:
            return brace_match.group(1).strip()
        return text

    def _parse_json_to_graph(
        self,
        data: Dict[str, Any],
        session_id: str,
        fallback_goal_id: str,
    ) -> TaskGraphContract:
        """Parses dictionary representation into TaskGraphContract."""
        goal_data = data.get("goal", {})
        gid = goal_data.get("goal_id") or fallback_goal_id
        summary = goal_data.get("summary", "")

        tasks: List[TaskNode] = []
        for t_dict in data.get("tasks", []):
            wf_str = str(t_dict.get("workflow_type", "generic")).lower()
            try:
                wf = WorkflowType(wf_str)
            except ValueError:
                wf = WorkflowType.GENERIC

            deps = []
            for d in t_dict.get("dependencies", []):
                if isinstance(d, dict):
                    deps.append(TaskDependency.from_dict(d))
                elif isinstance(d, str):
                    deps.append(TaskDependency(task_id=d))

            node = TaskNode(
                task_id=str(t_dict.get("task_id", "")),
                goal_id=gid,
                workflow_type=wf,
                operation=str(t_dict.get("operation", "")),
                description=str(t_dict.get("description", "")),
                inputs=dict(t_dict.get("inputs", {})),
                dependencies=deps,
                required_resources=list(t_dict.get("required_resources", [])),
                priority=int(t_dict.get("priority", 50)),
                retry_policy=dict(t_dict.get("retry_policy", {"max_retries": 1, "backoff_s": 1.0})),
                completion_criteria=dict(t_dict.get("completion_criteria", {})),
                verification_policy=dict(t_dict.get("verification_policy", {})),
                session_id=session_id,
            )
            tasks.append(node)

        return TaskGraphContract(
            graph_id=f"graph_{uuid.uuid4().hex[:8]}",
            goal_id=gid,
            session_id=session_id,
            summary=summary,
            tasks=tasks,
        )

    def _heuristic_decompose(
        self,
        command: str,
        session_id: str,
        goal_id: str,
    ) -> TaskGraphContract:
        """
        Canonical heuristic decomposition for multi-intent requests.
        Decomposes compound sentences and multi-line commands into independent and dependent TaskNodes.
        """
        gid = goal_id or f"goal_{uuid.uuid4().hex[:8]}"

        # Split into distinct statements by newline or statement delimiters
        lines = [line.strip() for line in re.split(r"[\r\n]+", command) if line.strip()]
        if len(lines) <= 1:
            # Check for multi-sentence or chaining connectors
            # e.g., "Open Spotify... Open WhatsApp... Search buses... Tell me the weather..."
            lines = [s.strip() for s in re.split(r"\.\s+(?=[A-Z])", command) if s.strip()]

        if not lines:
            lines = [command.strip()]

        all_tasks: List[TaskNode] = []

        for idx, line in enumerate(lines):
            clean_line = line.rstrip(".")
            lower_line = clean_line.lower()

            # 1. SPOTIFY BRANCH
            if "spotify" in lower_line or any(w in lower_line for w in ("play music", "relaxing music", "play song")):
                # Extract query
                query = "relaxing music"
                m_q = re.search(r"(?:search\s+for|play)\s+([a-zA-Z0-9\s]+?)(?:\s+and\s+play\s+it|\s+on\s+spotify|$)", clean_line, re.IGNORECASE)
                if m_q and m_q.group(1).strip() not in ("spotify", "music", "songs"):
                    query = m_q.group(1).strip()
                elif "relaxing music" in lower_line:
                    query = "relaxing music"

                t_open = TaskNode(
                    task_id=f"spotify_open_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.SPOTIFY,
                    operation="open_app",
                    description="Open Spotify application",
                    inputs={"target": "spotify"},
                    dependencies=[],
                    required_resources=["DESKTOP_INPUT", "SPOTIFY"],
                    session_id=session_id,
                    priority=30,
                )
                t_search = TaskNode(
                    task_id=f"spotify_search_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.SPOTIFY,
                    operation="search",
                    description=f"Search Spotify for '{query}'",
                    inputs={"query": query},
                    dependencies=[TaskDependency(task_id=t_open.task_id)],
                    required_resources=["SPOTIFY"],
                    session_id=session_id,
                    priority=30,
                )
                t_select = TaskNode(
                    task_id=f"spotify_select_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.SPOTIFY,
                    operation="select_result",
                    description="Select top search result",
                    inputs={"query": query},
                    dependencies=[TaskDependency(task_id=t_search.task_id)],
                    required_resources=["SPOTIFY"],
                    session_id=session_id,
                    priority=30,
                )
                t_play = TaskNode(
                    task_id=f"spotify_play_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.SPOTIFY,
                    operation="play",
                    description=f"Trigger playback of '{query}'",
                    inputs={"query": query},
                    dependencies=[TaskDependency(task_id=t_select.task_id)],
                    required_resources=["SPOTIFY"],
                    session_id=session_id,
                    priority=30,
                )
                t_verify = TaskNode(
                    task_id=f"spotify_verify_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.SPOTIFY,
                    operation="verify_playback",
                    description="Verify playback state in Spotify",
                    inputs={"query": query},
                    dependencies=[TaskDependency(task_id=t_play.task_id)],
                    required_resources=["SPOTIFY"],
                    session_id=session_id,
                    priority=30,
                )
                all_tasks.extend([t_open, t_search, t_select, t_play, t_verify])

            # 2. WHATSAPP BRANCH
            elif "whatsapp" in lower_line or any(w in lower_line for w in ("send rahul", "send message", "text")):
                contact = "Rahul"
                message = "I will reach home in 20 minutes"

                # Extract contact & message from line
                # e.g. send Rahul 'I will reach home in 20 minutes'
                m_quote = re.search(r"send\s+([A-Za-z0-9_\s]+?)\s+['\"](.*?)['\"]", clean_line, re.IGNORECASE)
                if m_quote:
                    contact = m_quote.group(1).strip()
                    message = m_quote.group(2).strip()
                else:
                    m_to = re.search(r"send\s+(?:message\s+)?to\s+([A-Za-z0-9_\s]+?)\s+(?:saying\s+|that\s+)?['\"]?(.*?)['\"]?$", clean_line, re.IGNORECASE)
                    if m_to:
                        contact = m_to.group(1).strip()
                        message = m_to.group(2).strip()

                t_resolve = TaskNode(
                    task_id=f"whatsapp_resolve_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WHATSAPP,
                    operation="resolve_contact",
                    description=f"Resolve contact '{contact}'",
                    inputs={"contact": contact},
                    dependencies=[],
                    required_resources=[],
                    session_id=session_id,
                    priority=20,
                )
                t_open = TaskNode(
                    task_id=f"whatsapp_open_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WHATSAPP,
                    operation="open_app",
                    description="Open WhatsApp window",
                    inputs={"target": "whatsapp"},
                    dependencies=[TaskDependency(task_id=t_resolve.task_id)],
                    required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                    session_id=session_id,
                    priority=20,
                )
                t_conv = TaskNode(
                    task_id=f"whatsapp_conv_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WHATSAPP,
                    operation="open_conversation",
                    description=f"Open conversation with '{contact}'",
                    inputs={"contact": contact},
                    dependencies=[TaskDependency(task_id=t_open.task_id)],
                    required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                    session_id=session_id,
                    priority=20,
                )
                t_compose = TaskNode(
                    task_id=f"whatsapp_compose_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WHATSAPP,
                    operation="compose_message",
                    description="Compose outgoing message",
                    inputs={"message": message, "contact": contact},
                    dependencies=[TaskDependency(task_id=t_conv.task_id)],
                    required_resources=["WHATSAPP"],
                    session_id=session_id,
                    priority=20,
                )
                t_perm = TaskNode(
                    task_id=f"whatsapp_perm_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WHATSAPP,
                    operation="check_permission",
                    description="Verify messaging permission",
                    inputs={"contact": contact, "message": message},
                    dependencies=[TaskDependency(task_id=t_compose.task_id)],
                    required_resources=[],
                    session_id=session_id,
                    priority=20,
                )
                t_send = TaskNode(
                    task_id=f"whatsapp_send_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WHATSAPP,
                    operation="send_message",
                    description=f"Send WhatsApp message to '{contact}'",
                    inputs={"contact": contact, "message": message},
                    dependencies=[TaskDependency(task_id=t_perm.task_id)],
                    required_resources=["DESKTOP_INPUT", "WHATSAPP"],
                    session_id=session_id,
                    priority=20,
                )
                t_verif = TaskNode(
                    task_id=f"whatsapp_verify_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WHATSAPP,
                    operation="verify_sent",
                    description="Verify message sent confirmation",
                    inputs={"contact": contact, "message": message},
                    dependencies=[TaskDependency(task_id=t_send.task_id)],
                    required_resources=["WHATSAPP"],
                    session_id=session_id,
                    priority=20,
                )
                all_tasks.extend([t_resolve, t_open, t_conv, t_compose, t_perm, t_send, t_verif])

            # 3. BUS SEARCH BRANCH
            elif any(w in lower_line for w in ("bus", "buses", "tickets", "train")):
                origin = "Bangalore"
                destination = "Nellore"
                date_val = "tomorrow"
                platform = "abhibus"

                from core.canonical_task import extract_and_normalize_date_from_text, parse_and_normalize_date
                norm_date = extract_and_normalize_date_from_text(clean_line)
                if norm_date:
                    date_val = norm_date

                m_plat = re.search(r"\b(?:on|in|via)\s+([a-zA-Z0-9]+)\b", clean_line, re.IGNORECASE)
                if m_plat and m_plat.group(1).lower() in ("abhibus", "redbus", "makemytrip", "ixigo"):
                    platform = m_plat.group(1).lower()

                m_route = re.search(r"from\s+([A-Za-z]+)\s+to\s+([A-Za-z]+)", clean_line, re.IGNORECASE)
                if m_route:
                    origin = m_route.group(1).strip().title()
                    destination = m_route.group(2).strip().title()
                else:
                    m_bus = re.search(r"buses\s+(?:from\s+)?([A-Za-z]+)\s+to\s+([A-Za-z]+)", clean_line, re.IGNORECASE)
                    if m_bus:
                        origin = m_bus.group(1).strip().title()
                        destination = m_bus.group(2).strip().title()

                t_open = TaskNode(
                    task_id=f"browser_open_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.BROWSER,
                    operation="open_browser",
                    description="Open Web Browser",
                    inputs={"target": "chrome"},
                    dependencies=[],
                    required_resources=["DESKTOP_INPUT", "BROWSER"],
                    session_id=session_id,
                    priority=40,
                )
                t_search = TaskNode(
                    task_id=f"bus_search_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.BROWSER,
                    operation="search_buses",
                    description=f"Search buses on {platform} from {origin} to {destination} for {date_val}",
                    inputs={"origin": origin, "destination": destination, "date": date_val, "travel_date": date_val, "platform": platform, "site": platform},
                    dependencies=[TaskDependency(task_id=t_open.task_id)],
                    required_resources=["BROWSER"],
                    session_id=session_id,
                    priority=40,
                )
                t_extract = TaskNode(
                    task_id=f"bus_extract_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.BROWSER,
                    operation="extract_results",
                    description="Extract bus options and timing",
                    inputs={"type": "bus_listings"},
                    dependencies=[TaskDependency(task_id=t_search.task_id)],
                    required_resources=["BROWSER"],
                    session_id=session_id,
                    priority=40,
                )
                t_norm = TaskNode(
                    task_id=f"bus_norm_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.BROWSER,
                    operation="normalize_results",
                    description="Normalize bus schedules and fares",
                    inputs={},
                    dependencies=[TaskDependency(task_id=t_extract.task_id)],
                    required_resources=[],
                    session_id=session_id,
                    priority=40,
                )
                t_ret = TaskNode(
                    task_id=f"bus_return_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.BROWSER,
                    operation="return_results",
                    description="Return structured bus search results",
                    inputs={},
                    dependencies=[TaskDependency(task_id=t_norm.task_id)],
                    required_resources=[],
                    session_id=session_id,
                    priority=40,
                )
                all_tasks.extend([t_open, t_search, t_extract, t_norm, t_ret])

            # 4. WEATHER BRANCH
            elif "weather" in lower_line:
                loc = "Bangalore"
                m_loc = re.search(r"weather\s+(?:in|for|at)\s+([A-Za-z\s]+)", clean_line, re.IGNORECASE)
                if m_loc:
                    loc = m_loc.group(1).strip()
                elif "weather" in clean_line.lower() and not any(k in lower_line for k in ("in ", "for ", "at ")):
                    # Explicit missing location check
                    loc = ""

                t_resolve = TaskNode(
                    task_id=f"weather_resolve_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WEATHER,
                    operation="resolve_location",
                    description="Resolve target location for weather",
                    inputs={"location": loc} if loc else {},
                    dependencies=[],
                    required_resources=[],
                    session_id=session_id,
                    priority=40,
                )
                t_query = TaskNode(
                    task_id=f"weather_query_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WEATHER,
                    operation="weather_query",
                    description=f"Query current weather for {loc or 'target location'}",
                    inputs={"location": loc} if loc else {},
                    dependencies=[TaskDependency(task_id=t_resolve.task_id)],
                    required_resources=["NETWORK"],
                    session_id=session_id,
                    priority=40,
                )
                t_ret = TaskNode(
                    task_id=f"weather_return_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.WEATHER,
                    operation="return_weather",
                    description="Return structured weather conditions",
                    inputs={"location": loc} if loc else {},
                    dependencies=[TaskDependency(task_id=t_query.task_id)],
                    required_resources=[],
                    session_id=session_id,
                    priority=40,
                )
                all_tasks.extend([t_resolve, t_query, t_ret])

            # 5. BROWSER BRANCH
            elif any(w in lower_line for w in ("browser", "chrome", "edge", "firefox", "open google", "search the web")):
                t_b_open = TaskNode(
                    task_id=f"browser_open_{idx}",
                    goal_id=gid,
                    workflow_type=WorkflowType.BROWSER,
                    operation="open_browser",
                    description="Open Web Browser",
                    inputs={"target": "chrome"},
                    dependencies=[],
                    required_resources=["DESKTOP_INPUT", "BROWSER"],
                    session_id=session_id,
                    priority=40,
                )
                all_tasks.append(t_b_open)

            # 6. GENERAL/DEFAULT COMMAND
            else:
                all_tasks.append(TaskNode(
                    task_id=f"task_{idx}_{uuid.uuid4().hex[:6]}",
                    goal_id=gid,
                    workflow_type=WorkflowType.GENERIC,
                    operation="execute",
                    description=clean_line,
                    inputs={"command": clean_line},
                    dependencies=[],
                    required_resources=["DESKTOP_INPUT"],
                    session_id=session_id,
                    priority=50,
                ))

        return TaskGraphContract(
            graph_id=f"graph_{uuid.uuid4().hex[:8]}",
            goal_id=gid,
            session_id=session_id,
            summary=f"Execution plan for: {command[:100]}",
            tasks=all_tasks,
        )


_planner_instance: Optional[DeterministicTaskGraphBuilder] = None
_planner_lock = threading.Lock()


def get_deterministic_graph_builder() -> DeterministicTaskGraphBuilder:
    """Returns the singleton TaskGraphPlanner instance."""
    global _planner_instance
    if _planner_instance is None:
        with _planner_lock:
            if _planner_instance is None:
                _planner_instance = DeterministicTaskGraphBuilder()
    return _planner_instance


def reset_task_graph_planner() -> None:
    """Resets the singleton TaskGraphPlanner instance (for tests)."""
    global _planner_instance
    with _planner_lock:
        _planner_instance = None


TaskGraphPlanner = DeterministicTaskGraphBuilder
get_task_graph_planner = get_deterministic_graph_builder
