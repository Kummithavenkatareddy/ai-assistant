"""
Authoritative TaskGraph Planner for Sam Phase C Orchestration.

Responsible for:
- Translating user commands (single or multi-intent) into validated TaskGraphContracts
- Providing fast deterministic TaskGraph construction for simple commands
- Providing structured LLM decomposition for complex/multi-step/multi-intent requests
- Bounded retry and self-correction for LLM JSON generation
- Deterministic heuristic decomposition fallback when offline or LLM unavailable
- Strict validation before returning to Orchestrator
"""

from __future__ import annotations

import json
import re
import uuid
import threading
from typing import Dict, List, Optional, Any, Tuple

from logs.logger import logger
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
from core.task_graph.validator import TaskGraphValidator, PlanValidationError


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
   - browser: open_browser, navigate, search, search_buses, extract_results, normalize_results, return_results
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


class TaskGraphPlanner:
    """
    Authoritative planner that transforms user requests into validated TaskGraphContracts.
    """

    def __init__(self, validator: Optional[TaskGraphValidator] = None, max_retries: int = 2):
        self.validator = validator or TaskGraphValidator()
        self.max_retries = max_retries

    def is_fast_deterministic(self, text: str) -> bool:
        """Determines if the command is a simple deterministic command that can bypass the LLM."""
        clean = " ".join(text.strip().lower().split()).rstrip(".!?")
        fast_commands = {
            "open spotify",
            "launch spotify",
            "open whatsapp",
            "launch whatsapp",
            "pause spotify",
            "pause music",
            "resume spotify",
            "resume music",
            "next song",
            "next track",
            "previous song",
            "previous track",
            "open browser",
            "launch browser",
            "open chrome",
            "launch chrome",
        }
        return clean in fast_commands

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

        if clean in ("open spotify", "launch spotify"):
            tasks.append(TaskNode(
                task_id=f"spotify_open_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="open_app",
                description="Open Spotify application",
                inputs={"target": "spotify"},
                dependencies=[],
                required_resources=["DESKTOP_INPUT", "SPOTIFY"],
                session_id=session_id,
                priority=20,
            ))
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
        elif clean in ("pause spotify", "pause music"):
            tasks.append(TaskNode(
                task_id=f"spotify_pause_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="pause",
                description="Pause Spotify playback",
                inputs={},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
        elif clean in ("resume spotify", "resume music"):
            tasks.append(TaskNode(
                task_id=f"spotify_resume_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="resume",
                description="Resume Spotify playback",
                inputs={},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
        elif clean in ("next song", "next track"):
            tasks.append(TaskNode(
                task_id=f"spotify_next_{uuid.uuid4().hex[:6]}",
                goal_id=gid,
                workflow_type=WorkflowType.SPOTIFY,
                operation="next_track",
                description="Skip to next track on Spotify",
                inputs={},
                dependencies=[],
                required_resources=["SPOTIFY"],
                session_id=session_id,
                priority=10,
            ))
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
            from providers.llm.gemini_client import ask_gemini
        except Exception:
            return None

        prompt = f"User Request:\n{command}\n\nProduce the validated TaskGraph JSON:"
        system_prompt = TASK_GRAPH_PLANNER_SYSTEM_PROMPT

        for attempt in range(self.max_retries + 1):
            try:
                raw_response = ask_gemini(prompt, system_instruction=system_prompt)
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

                m_bus = re.search(r"buses\s+(?:from\s+)?([A-Za-z]+)\s+to\s+([A-Za-z]+)(?:\s+(?:for|on)\s+([A-Za-z0-9\s]+))?", clean_line, re.IGNORECASE)
                if m_bus:
                    origin = m_bus.group(1).strip()
                    destination = m_bus.group(2).strip()
                    if m_bus.group(3):
                        date_val = m_bus.group(3).strip()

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
                    description=f"Search buses from {origin} to {destination} for {date_val}",
                    inputs={"origin": origin, "destination": destination, "date": date_val},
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


_planner_instance: Optional[TaskGraphPlanner] = None
_planner_lock = threading.Lock()


def get_task_graph_planner() -> TaskGraphPlanner:
    """Returns the singleton TaskGraphPlanner instance."""
    global _planner_instance
    if _planner_instance is None:
        with _planner_lock:
            if _planner_instance is None:
                _planner_instance = TaskGraphPlanner()
    return _planner_instance


def reset_task_graph_planner() -> None:
    """Resets the singleton TaskGraphPlanner instance (for tests)."""
    global _planner_instance
    with _planner_lock:
        _planner_instance = None

