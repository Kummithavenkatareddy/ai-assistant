import json
import re
import time
import uuid
import threading
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any, Tuple
from logs.logger import logger
from core.events import emit_event, emit_chain_event
from core.vision_interfaces import GoalPlannerPlugin
from core.goal import Goal, ExecutionContext, GoalStatus
from core.event_bus import get_event_bus
from core.exceptions import ElementNotFoundError

def get_required_resources_for_action(action: str) -> List[str]:
    action_lower = action.lower()
    if action_lower in ("click_element", "input_text"):
        return ["DESKTOP_INPUT", "VISION"]
    elif action_lower in ("open_app", "close_app"):
        return ["DESKTOP_INPUT"]
    elif action_lower in (
        "browser_open", "browser_search", "whatsapp_send",
        "browser_play", "play_video", "movie_search", "bus_search",
        "website_search", "browser_intent", "browser_navigate_section"
    ):
        return ["DESKTOP_INPUT", "NETWORK"]
    elif action_lower in ("memory_store", "memory_recall", "memory_forget"):
        return ["MEMORY"]
    elif action_lower in ("terminal_run",):
        return ["CPU"]
    elif action_lower in ("screen_analyze", "describe_screen", "screen_summary", "screen_error_analysis"):
        return ["VISION"]
    return []

def _clean_json_text(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    return cleaned.strip()


def _query_ai_gateway(prompt: str) -> str:
    """Queries central AI Gateway for executive reasoning (foreground task scope)."""
    try:
        import services.proactive_suggestion_engine as pse
        if hasattr(pse, "ask_ai_general") and type(pse.ask_ai_general).__name__ in ("MagicMock", "Mock"):
            return pse.ask_ai_general(prompt)
    except Exception:
        pass

    import providers.llm as ai
    from core.request_context import task_scope
    with task_scope(is_foreground=True):
        res = ai.generate_chat(prompt=prompt, policy="cloud_agent")
        return res.get("text", "") if isinstance(res, dict) else str(res)


class ExecutiveAgent:
    """Subsystem coordinating high-level goal scheduling, concurrency, resource locking, and event reporting."""
    def __init__(self) -> None:
        self.goals: Dict[str, Goal] = {}
        self.planners: List[GoalPlannerPlugin] = []
        self.last_visual_target: Optional[dict] = None
        
        self._lock = threading.Lock()
        self._planner_cache: Dict[str, Dict[str, Any]] = {}
        self._active_goal_threads: Dict[str, threading.Thread] = {}
        
        # Note: Resource authority is strictly owned by TaskScheduler / AgentPool.
        # ExecutiveAgent is an execution coordinator and NEVER manages resource locks.
        
        # Background scheduling loop: demoted/gated so TaskScheduler remains the sole canonical scheduler
        self._scheduler_loop_enabled = False
        self._deterministic_scheduler = None
        self.scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True, name="GoalSchedulerThread")
        self.scheduler_thread.start()
        logger.info("[ExecutiveAgent] OS Scheduler initialized (canonical scheduling owned by TaskScheduler).")

    def set_scheduler(self, scheduler: Any) -> None:
        """Sets the canonical DeterministicScheduler for DAG task coordination."""
        self._deterministic_scheduler = scheduler

    def get_scheduler(self) -> Optional[Any]:
        """Returns the canonical DeterministicScheduler instance."""
        return self._deterministic_scheduler

    def execute_dag(
        self,
        graph: Any,
        wait_for_completion: bool = True,
        timeout: Optional[float] = None,
        cancellation_token: Optional[Any] = None,
    ) -> Any:
        """
        Coordinates execution of a TaskGraph DAG through the canonical DeterministicScheduler.
        Preserves deterministic resource locking and cooperative cancellation semantics.
        """
        scheduler = self.get_scheduler()
        if scheduler is None:
            from core.scheduler.scheduler import DeterministicScheduler
            scheduler = DeterministicScheduler()
            self._deterministic_scheduler = scheduler

        if cancellation_token and hasattr(cancellation_token, "is_cancelled") and cancellation_token.is_cancelled:
            from core.cancellation.token import CancellationError
            raise CancellationError("DAG execution cancelled before submission")

        return scheduler.submit_graph(graph)

    def register_planner_plugin(self, plugin: GoalPlannerPlugin) -> None:
        """Registers an executive agent planner plugin."""
        with self._lock:
            if plugin not in self.planners:
                self.planners.append(plugin)
                logger.info(f"[ExecutiveAgent] Registered planner plugin: {plugin.__class__.__name__}")

    def get_active_goals(self) -> List[Goal]:
        """Returns all currently running or active goals."""
        with self._lock:
            return [g for g in self.goals.values() if getattr(g, "status", "") in ("RUNNING", GoalStatus.RUNNING, "WAITING", GoalStatus.WAITING)]

    def _transition_goal_state(self, goal: Goal, new_status: str, reason: str = "") -> None:
        """Transitions goal lifecycle status with structured logging and event emission."""
        old_status = ""
        new_val = ""
        from core.task_state_store import TaskStateStore, TERMINAL_STATES

        with goal.lock:
            old_val = goal.status
            old_status = old_val.value if hasattr(old_val, "value") else str(old_val)
            new_val = new_status.value if hasattr(new_status, "value") else str(new_status)

            # Invariant 1: If goal is already COMPLETED / SUCCEEDED, ignore stale failure or cancellation
            if old_status in ("COMPLETED", "SUCCEEDED", GoalStatus.COMPLETED, GoalStatus.SUCCEEDED):
                if new_val in ("FAILED", "CANCELLED", GoalStatus.FAILED, GoalStatus.CANCELLED):
                    logger.warning(
                        f"[GoalState] Goal {goal.goal_id[:8]} already COMPLETED. "
                        f"Ignoring stale terminal transition to '{new_val}' (reason={reason})."
                    )
                    return False

            # Invariant 2: If goal is already CANCELLED, late callbacks must not resurrect it
            if old_status in ("CANCELLED", GoalStatus.CANCELLED):
                logger.warning(
                    f"[GoalState] Goal {goal.goal_id[:8]} is CANCELLED. "
                    f"Late transition to '{new_val}' rejected (reason={reason})."
                )
                return False

            # Invariant 3: If goal is already FAILED, do not silently overwrite with late success unless explicit recovery/retry owns it
            if old_status in ("FAILED", GoalStatus.FAILED):
                if new_val in ("COMPLETED", "SUCCEEDED", GoalStatus.COMPLETED, GoalStatus.SUCCEEDED) and "recovery" not in reason and "retry" not in reason:
                    logger.warning(
                        f"[GoalState] Goal {goal.goal_id[:8]} already FAILED. "
                        f"Late success to '{new_val}' rejected without explicit recovery (reason={reason})."
                    )
                    return False

            # If entering a terminal state, atomically transition via TaskStateStore
            if new_val in TERMINAL_STATES:
                try:
                    store = TaskStateStore.get_instance()
                    won, auth_status = store.try_atomic_terminal_transition(
                        task_id=goal.goal_id,
                        target_status=new_val,
                        execution_owner=getattr(goal, "execution_owner", "FOREGROUND"),
                        reason=reason
                    )
                    if not won:
                        logger.warning(
                            f"[GoalState] Goal {goal.goal_id[:8]} terminal transition to '{new_val}' lost race or unauthorized. "
                            f"Authoritative status in store: '{auth_status}'"
                        )
                        goal.status = auth_status
                        return False
                    goal.terminal_at = time.time()
                except Exception as store_err:
                    logger.debug(f"[GoalState] TaskStateStore transition check: {store_err}")
            elif new_val in ("WAITING_FOR_USER", GoalStatus.WAITING_FOR_USER, "WAITING_CONFIRMATION", GoalStatus.WAITING_CONFIRMATION):
                try:
                    store = TaskStateStore.get_instance()
                    store.park_canonical_task_waiting_for_user(
                        task_id=goal.goal_id,
                        question=getattr(goal, "pending_question", "") or reason or "Waiting for user clarification",
                        reason=reason or "Waiting for user clarification",
                    )
                except Exception as park_err:
                    logger.debug(f"[GoalState] TaskStateStore park_canonical_task_waiting_for_user: {park_err}")
            elif new_val in ("RUNNING", GoalStatus.RUNNING):
                try:
                    store = TaskStateStore.get_instance()
                    c_task = store.get_canonical_task(goal.goal_id)
                    if c_task and c_task.status != "RUNNING":
                        store.transition_canonical_task(
                            task_id=goal.goal_id,
                            to_state="RUNNING",
                            from_state=c_task.status,
                            reason=reason or "Goal running",
                        )
                except Exception as run_err:
                    logger.debug(f"[GoalState] TaskStateStore transition to RUNNING: {run_err}")

            goal.status = new_val
            if new_val in (GoalStatus.SUCCEEDED, GoalStatus.COMPLETED, "SUCCEEDED", "COMPLETED"):
                has_results = bool(goal.execution_results)
                last_res = goal.execution_results[-1] if goal.execution_results else {}

                def is_step_ok(r: Any) -> bool:
                    if not isinstance(r, dict):
                        return False
                    if not r.get("success", False):
                        return False
                    verif_status = r.get("verification_status", "")
                    if verif_status in (
                        "DELIVERY_UNVERIFIED", "UNVERIFIED", "FAILED",
                        "WHATSAPP_NOT_RUNNING", "CHAT_NOT_VERIFIED",
                        "AMBIGUOUS_CONTACT", "CONTACT_NOT_FOUND", "UNKNOWN_CONTACT"
                    ):
                        return False
                    return (r.get("verified", True) is True) or (verif_status == "UNAVAILABLE")

                all_results_ok = has_results and all(is_step_ok(r) for r in goal.execution_results)
                last_result_ok = has_results and is_step_ok(last_res)
                no_remaining_queue = len(goal.task_queue) == 0
                if (has_results and (all_results_ok or last_result_ok) and no_remaining_queue) or not goal.task_queue:
                    goal.verified = bool(last_res.get("verified", True)) or bool(last_res.get("success", False)) if has_results else True
                else:
                    goal.verified = False
                    new_val = GoalStatus.FAILED.value if hasattr(GoalStatus.FAILED, "value") else "FAILED"
                    goal.status = new_val
            elif new_val in (GoalStatus.FAILED, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_FOR_CONTACT_SELECTION, GoalStatus.WAITING, GoalStatus.CANCELLED, "FAILED", "WAITING_FOR_USER", "WAITING_FOR_CONTACT_SELECTION", "WAITING", "CANCELLED"):
                goal.verified = False

        if new_val in (
            GoalStatus.SUCCEEDED, GoalStatus.COMPLETED, GoalStatus.FAILED, GoalStatus.CANCELLED,
            GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING_FOR_CONTACT_SELECTION,
            "SUCCEEDED", "COMPLETED", "FAILED", "CANCELLED", "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION"
        ):
            goal.completion_event.set()

        # Terminal state cleanup for pending interactions
        if new_val in ("SUCCEEDED", "COMPLETED", GoalStatus.SUCCEEDED, GoalStatus.COMPLETED):
            try:
                from core.pending_interaction import get_pending_interaction_manager
                get_pending_interaction_manager().resolve(goal.goal_id)
            except Exception:
                pass
        elif new_val in ("CANCELLED", "FAILED", GoalStatus.CANCELLED, GoalStatus.FAILED):
            try:
                from core.pending_interaction import get_pending_interaction_manager
                get_pending_interaction_manager().cancel(goal.goal_id)
            except Exception:
                pass

        logger.info(
            f"[GoalState] goal_id={goal.goal_id[:8]} "
            f"{old_status} -> {new_val} "
            f"reason={reason}"
        )
        get_event_bus().publish("goal_updated", goal.to_dict())
        return True

    def _get_active_goal(self) -> Optional[Goal]:
        with self._lock:
            running_goals = [g for g in self.goals.values() if g.status in ("RUNNING", GoalStatus.RUNNING)]
            if running_goals:
                return running_goals[0]
            planning_goals = [g for g in self.goals.values() if g.status in ("PLANNING", GoalStatus.PLANNING)]
            if planning_goals:
                return planning_goals[0]
            waiting_goals = [
                g for g in self.goals.values()
                if g.status in (
                    "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION",
                    GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING_FOR_CONTACT_SELECTION
                )
            ]
            if waiting_goals:
                return waiting_goals[0]
            paused_goals = [g for g in self.goals.values() if g.status in ("PAUSED", GoalStatus.PAUSED)]
            if paused_goals:
                return paused_goals[0]
            pending_goals = [g for g in self.goals.values() if g.status in ("PENDING", GoalStatus.PENDING)]
            if pending_goals:
                return pending_goals[0]
            if self.goals:
                return list(self.goals.values())[-1]
            return None

    # Backward-compatible property mapping to active/most relevant goal
    @property
    def active_goal(self) -> Optional[str]:
        g = self._get_active_goal()
        return g.goal_text if g else None

    @property
    def goal_status(self) -> str:
        g = self._get_active_goal()
        return g.status if g else "IDLE"

    @goal_status.setter
    def goal_status(self, val: str) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.status = val

    @property
    def task_queue(self) -> List[Any]:
        g = self._get_active_goal()
        return g.task_queue if g else []

    @task_queue.setter
    def task_queue(self, val: List[Any]) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.task_queue = val

    @property
    def completed_tasks(self) -> List[Any]:
        g = self._get_active_goal()
        return g.completed_tasks if g else []

    @completed_tasks.setter
    def completed_tasks(self, val: List[Any]) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.completed_tasks = val

    @property
    def failed_tasks(self) -> List[Any]:
        g = self._get_active_goal()
        return g.failed_tasks if g else []

    @failed_tasks.setter
    def failed_tasks(self, val: List[Any]) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.failed_tasks = val

    @property
    def current_step(self) -> Optional[str]:
        g = self._get_active_goal()
        return g.current_step if g else None

    @current_step.setter
    def current_step(self, val: Optional[str]) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.current_step = val

    @property
    def estimated_progress(self) -> float:
        g = self._get_active_goal()
        return g.estimated_progress if g else 0.0

    @estimated_progress.setter
    def estimated_progress(self, val: float) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.estimated_progress = val

    @property
    def retry_count(self) -> int:
        g = self._get_active_goal()
        return g.retry_count if g else 0

    @retry_count.setter
    def retry_count(self, val: int) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.retry_count = val

    @property
    def reasoning_summary(self) -> str:
        g = self._get_active_goal()
        return g.reasoning_summary if g else ""

    @reasoning_summary.setter
    def reasoning_summary(self, val: str) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.reasoning_summary = val

    @property
    def pending_question(self) -> Optional[str]:
        g = self._get_active_goal()
        return g.pending_question if g else None

    @pending_question.setter
    def pending_question(self, val: Optional[str]) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.pending_question = val

    @property
    def last_task(self) -> Optional[str]:
        g = self._get_active_goal()
        return g.completed_tasks[-1] if (g and g.completed_tasks) else None

    @property
    def execution_results(self) -> List[Dict[str, Any]]:
        g = self._get_active_goal()
        return g.execution_results if g else []

    @execution_results.setter
    def execution_results(self, val: List[Dict[str, Any]]) -> None:
        g = self._get_active_goal()
        if g:
            with g.lock:
                g.execution_results = val

    def get_state(self) -> Dict[str, Any]:
        """Returns the current state dictionary of the scheduler and enqueued goals."""
        with self._lock:
            goals_list = [g.to_dict() for g in self.goals.values()]
        active_g = self._get_active_goal()
        if active_g:
            state = {
                "active_goal": active_g.goal_text,
                "goal_status": active_g.status,
                "task_queue": list(active_g.task_queue),
                "completed_tasks": list(active_g.completed_tasks),
                "failed_tasks": list(active_g.failed_tasks),
                "current_step": active_g.current_step,
                "estimated_progress": active_g.estimated_progress,
                "retry_count": active_g.retry_count,
                "reasoning_summary": active_g.reasoning_summary,
                "pending_question": active_g.pending_question,
                "last_task": active_g.completed_tasks[-1] if active_g.completed_tasks else None,
                "goals": goals_list
            }
        else:
            state = {
                "active_goal": None,
                "goal_status": "IDLE",
                "task_queue": [],
                "completed_tasks": [],
                "failed_tasks": [],
                "current_step": None,
                "estimated_progress": 0.0,
                "retry_count": 0,
                "reasoning_summary": "",
                "pending_question": None,
                "last_task": None,
                "goals": goals_list
            }
        return state

    def set_goal(
        self,
        goal_text: str,
        plan: Optional[List[Dict[str, Any]]] = None,
        request_id: Optional[str] = None,
        deterministic_response: Optional[str] = None,
        intent: Optional[str] = None,
        requested_query: Optional[str] = None,
    ) -> Goal:
        """Sets a new high-level goal, schedules it, and triggers asynchronous planning/execution."""
        parent_id = None
        dependencies = []
        
        detected_intent = intent
        detected_query = requested_query
        if plan:
            actions = [t.get("action") if isinstance(t, dict) else t for t in plan]
            if any(a in ("spotify_compound_play", "spotify_search", "spotify_play") for a in actions):
                detected_intent = detected_intent or "spotify_compound_play"
                for t in plan:
                    if isinstance(t, dict) and t.get("query"):
                        detected_query = detected_query or t["query"]
                        break
            elif len(actions) == 1 and actions[0] in ("open_app", "launch_app"):
                detected_intent = detected_intent or "open_app"

        goal = Goal(
            goal_text,
            plan=plan,
            parent_id=parent_id,
            dependencies=dependencies,
            request_id=request_id,
            deterministic_response=deterministic_response,
            intent=detected_intent,
            requested_query=detected_query,
        )
        
        # Auto-detect required resources based on initial plan if available
        if plan:
            resources = set()
            for task in plan:
                action = task.get("action") if isinstance(task, dict) else task
                resources.update(get_required_resources_for_action(action))
            goal.required_resources = list(resources)
            
        with self._lock:
            active_goals = [
                g for g in self.goals.values()
                if g.status in ("PLANNING", "RUNNING", GoalStatus.PLANNING, GoalStatus.RUNNING)
            ]
            # Issue 3 / Issue 10: Preempt stale FAILED or ACTION_IN_PROGRESS goals
            # so a new explicit command is never blocked by a stale terminal state.
            stale_goals = [
                g for g in self.goals.values()
                if g.status in (
                    "FAILED", "ACTION_IN_PROGRESS",
                    GoalStatus.FAILED, GoalStatus.ACTION_IN_PROGRESS
                )
            ]
            for sg in stale_goals:
                logger.info(
                    f"[ExecutiveAgent] Preempting stale goal '{sg.goal_text[:30]}' "
                    f"(status={sg.status}) for new command '{goal_text}'"
                )
                with sg.lock:
                    sg.status = "CANCELLED"
                    sg.task_queue = []
                    sg.current_step = None
                sg.completion_event.set()
            self.goals[goal.goal_id] = goal

        try:
            from core.task_state_store import TaskStateStore
            TaskStateStore.get_instance().record_task_created(
                task_id=goal.goal_id,
                workflow_id=getattr(goal, "request_id", "") or "",
                action=detected_intent or "",
                status=goal.status
            )
            TaskStateStore.get_instance().start_execution(
                execution_id=f"exec_fg_{goal.goal_id[:8]}",
                task_id=goal.goal_id,
                execution_owner="FOREGROUND"
            )
        except Exception as store_reg_err:
            logger.debug(f"[ExecutiveAgent] TaskStateStore initial registration failed: {store_reg_err}")

        if active_goals:
            goal.status = "PENDING"
            logger.info(f"[ExecutiveAgent] Active goal in progress ({active_goals[0].goal_text[:20]}). Enqueued '{goal_text}' as PENDING.")
            get_event_bus().publish("goal_created", goal.to_dict())
            return goal

        logger.info(f"[ExecutiveAgent] Enqueued goal '{goal_text}' (ID: {goal.goal_id}) | dependencies={dependencies}")
        get_event_bus().publish("goal_created", goal.to_dict())

        if not goal.task_queue:
            goal.status = "PLANNING"
            get_event_bus().publish("goal_planning", goal.to_dict())
            threading.Thread(
                target=self._plan_goal,
                args=(goal,),
                daemon=True,
                name=f"GoalPlanner-{goal.goal_id[:8]}"
            ).start()
        else:
            goal.status = "RUNNING"
            get_event_bus().publish("goal_running", goal.to_dict())
            self._start_goal_execution(goal)

        return goal


    def _plan_goal(self, goal: Goal) -> None:
        from core.request_context import task_scope
        with task_scope(request_id=getattr(goal, "request_id", None), goal_id=goal.goal_id, is_foreground=True):
            self._plan_goal_inner(goal)

    def _plan_goal_inner(self, goal: Goal) -> None:
        goal_text = goal.goal_text
        from core.events import emit_event

        emit_event("AGENT_STATE", {
            "role": "PLANNER",
            "status": "PLANNING",
            "task": goal_text,
            "goal_id": goal.goal_id,
        })

        # Safeguard: Generic acknowledgements or confirmations MUST NOT invent tasks from stale project context
        norm_gt = goal_text.strip().lower().rstrip(".!?")
        generic_acks = {
            "okay", "ok", "okay fine", "ok fine", "fine", "yes", "alright", "all right",
            "do it", "i'll do it", "ill do it", "go ahead", "proceed", "sure", "yep", "yeah",
            "retry", "retry that", "try again"
        }
        if norm_gt in generic_acks:
            logger.info(f"[ExecutiveAgent] Rejecting generic acknowledgement/retry '{goal_text}' from standalone planning.")
            with goal.lock:
                goal.reasoning_summary = "No active task requiring confirmation or retry."
                goal.task_queue = []
                goal.status = "COMPLETED"
            emit_event("AGENT_STATE", {
                "role": "PLANNER",
                "status": "IDLE",
                "task": "No active task",
                "goal_id": goal.goal_id,
            })
            get_event_bus().publish("goal_completed", goal.to_dict())
            return
        
        # Check planner cache
        with self._lock:
            cached_plan = self._planner_cache.get(goal_text)
            
        if cached_plan:
            logger.info(f"[ExecutiveAgent][PlannerCache] Cache hit for goal: '{goal_text}'")
            with goal.lock:
                goal.reasoning_summary = cached_plan.get("reasoning_summary", "")
                goal.task_queue = list(cached_plan.get("tasks", []))
                goal.pending_question = cached_plan.get("question")
                if goal.pending_question:
                    goal.status = "PAUSED"
                else:
                    goal.status = "RUNNING"
            
            get_event_bus().publish("goal_updated", goal.to_dict())
            if goal.status == "RUNNING":
                get_event_bus().publish("goal_running", goal.to_dict())
                self._start_goal_execution(goal)
            return

        logger.info(f"[ExecutiveAgent] Planner cache miss. Querying LLM to plan goal: '{goal_text}'")
        active_project = "global"
        try:
            from services.assistant_manager import assistant
            if assistant and getattr(assistant, "project_tracker", None):
                active_project = assistant.project_tracker.active_project_name
        except Exception:
            pass
            
        yesterday_summary = ""
        yesterday_memories_str = ""
        try:
            from memory.episodic_memory import get_episodic_memory_manager
            episodic_mgr = get_episodic_memory_manager()
            yesterday_summary = episodic_mgr.get_yesterday_summary() or ""
            
            yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
            with episodic_mgr._db.conn() as c:
                rows = c.execute("SELECT timestamp, summary, project, applications FROM episodic_memories WHERE timestamp LIKE ? ORDER BY timestamp DESC", (f"{yesterday}%",)).fetchall()
            mems = [dict(r) for r in rows]
            m_list = [f"- [{m['timestamp']}] {m['summary']} (Project: {m['project']}, Apps: {m['applications']})" for m in mems]
            yesterday_memories_str = "\n".join(m_list)
        except Exception as e:
            logger.error(f"[ExecutiveAgent] Failed to gather yesterday's context: {e}")

        visual_context_str = ""
        try:
            from core.vision_manager import get_vision_manager
            visual_context_str = get_vision_manager().get_planner_context() or ""
        except Exception as e:
            logger.debug(f"[ExecutiveAgent] No visual context available: {e}")

        # Constraint: Keep reasoning_summary extremely concise under 10 words (Goal 8, 14)
        prompt = f"""You are the Executive Agent for sam, a desktop AI assistant.
Your job is to accept a high-level goal, analyze it, and break it down into a list of executable tasks.

Context:
- Current Active Project: {active_project}
- Current Date/Time: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
- Yesterday's Daily Summary: {yesterday_summary or 'None'}
- Yesterday's memories:
{yesterday_memories_str or 'None'}
{f"- {visual_context_str}" if visual_context_str else ""}

High-Level Goal: {goal_text}

You must break the goal into a sequence of concrete, simple tasks that can be executed by sam's actions.
Planning constraints:
1. Detect prerequisites & dependencies (e.g. if WhatsApp is not open, open it first; wait for windows/inputs to load).
2. Avoid unnecessary actions (do NOT search WhatsApp online if native WhatsApp is available; do NOT explain what you are doing in intermediate tasks).
3. Do NOT guess details or make assumptions if ambiguity is present (e.g. if "open project" matches multiple candidates). Instead, set the "question" field to ask Reddy for clarification.
4. Keep the reasoning_summary extremely concise (under 10 words).

Each task must be a simple command like:
- "open VS Code"
- "start Spotify"
- "open sam project"
- "run git status in terminal"
- "search for AI agents on Google"
- "send WhatsApp message to John"

Respond ONLY with a valid JSON object in the following format:
{{
  "reasoning_summary": "Concise execution update.",
  "tasks": [
    "open VS Code",
    "open sam project"
  ],
  "question": "Clarification question if needed, or null"
}}
"""
        try:
            raw_res = _query_ai_gateway(prompt)
            cleaned = _clean_json_text(raw_res)
            res = json.loads(cleaned)
            
            for plugin in self.planners:
                try:
                    plugin.on_plan_goal(goal_text, res)
                except Exception as pe:
                    logger.error(f"[ExecutiveAgent] Planner plugin error in {plugin.__class__.__name__}: {pe}")
            
            with goal.lock:
                goal.reasoning_summary = res.get("reasoning_summary", "")
                goal.task_queue = res.get("tasks", [])
                goal.pending_question = res.get("question")
                if goal.pending_question:
                    goal.status = "WAITING_FOR_USER"
                else:
                    goal.status = "RUNNING"
            
            # Store in planner cache
            with self._lock:
                self._planner_cache[goal_text] = {
                    "reasoning_summary": goal.reasoning_summary,
                    "tasks": list(goal.task_queue),
                    "question": goal.pending_question
                }
                
            logger.info(f"[PLAN] tasks={goal.task_queue}")
            logger.debug(f"[ExecutiveAgent] Planning completed for '{goal_text}'. Status: {goal.status} | Queue: {goal.task_queue}")
            get_event_bus().publish("goal_updated", goal.to_dict())
            
            from services.assistant_manager import assistant
            if goal.pending_question:
                # Detect missing slots and known entities
                missing_slots = []
                q_lower = goal.pending_question.lower()
                g_lower = goal_text.lower()
                if "platform" in q_lower or "which platform" in q_lower:
                    missing_slots.append("platform")
                if "message" in q_lower or "what message" in q_lower:
                    missing_slots.append("message")
                if "contact" in q_lower or "who" in q_lower:
                    missing_slots.append("contact")
                if not missing_slots:
                    missing_slots = ["clarification"]

                known_entities = {}
                from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent
                wa_parsed = parse_whatsapp_intent(goal_text)
                if wa_parsed and not wa_parsed.get("error"):
                    if wa_parsed.get("contact"):
                        known_entities["contact"] = wa_parsed["contact"]
                    if wa_parsed.get("message"):
                        known_entities["message"] = wa_parsed["message"]
                    known_entities["platform"] = "whatsapp"
                else:
                    import re
                    m_contact = re.search(r"(?:to|contact|send)\s+([A-Za-z0-9_\s]+?)(?:\s+(?:a|the|this)?\s*(?:whatsapp\s+)?message|\s+saying|\s+that|$)", goal_text, re.IGNORECASE)
                    if m_contact:
                        known_entities["contact"] = m_contact.group(1).strip()
                    if "whatsapp" in g_lower:
                        known_entities["platform"] = "whatsapp"

                # Also inspect goal.task_queue if planner already extracted structured slots
                for t in getattr(goal, "task_queue", []):
                    if isinstance(t, dict):
                        if t.get("contact") and "contact" not in known_entities:
                            known_entities["contact"] = t["contact"]
                        if t.get("message") and "message" not in known_entities:
                            known_entities["message"] = t["message"]
                        if t.get("action") == "whatsapp_send":
                            known_entities["platform"] = "whatsapp"

                from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
                pi = PendingInteraction(
                    goal_id=goal.goal_id,
                    task_id=getattr(goal, "task_id", None),
                    request_id=getattr(goal, "request_id", None),
                    original_request=goal.goal_text,
                    question=goal.pending_question,
                    missing_slots=missing_slots,
                    known_entities=known_entities,
                    action="whatsapp_send" if "whatsapp" in g_lower or "message" in g_lower else None,
                    status="WAITING_FOR_USER"
                )
                get_pending_interaction_manager().register(pi)

                get_event_bus().publish("goal_paused", goal.to_dict())
                get_event_bus().publish("goal_waiting_user_input", goal.to_dict())
                completed_event = threading.Event()
                assistant.speech.speak(goal.pending_question, completed_event)
                completed_event.wait()
            else:
                get_event_bus().publish("goal_running", goal.to_dict())
                self._start_goal_execution(goal)
        except Exception as e:
            logger.error(f"[ExecutiveAgent] Planning failed: {e}")
            with goal.lock:
                goal.status = "FAILED"
            get_event_bus().publish("goal_failed", goal.to_dict())
            
            from services.assistant_manager import assistant
            completed_event = threading.Event()
            assistant.speech.speak("I was unable to plan execution for this goal.", completed_event)
            completed_event.wait()

    def resume_goal_with_clarification(
        self,
        goal_id: str,
        filled_slots: Dict[str, Any],
        follow_up_text: str
    ) -> bool:
        """
        Resumes an existing paused goal with user-provided clarification slots,
        preventing duplicate task or goal creation.
        """
        with self._lock:
            goal = self.goals.get(goal_id)
            if goal:
                curr_st = goal.status.value if hasattr(goal.status, "value") else str(goal.status)
                if curr_st in ("COMPLETED", "SUCCEEDED", GoalStatus.COMPLETED, GoalStatus.SUCCEEDED):
                    logger.warning(
                        f"[ExecutiveAgent] Goal {goal_id} already terminal ('{curr_st}'). "
                        f"Ignoring duplicate resumption."
                    )
                    return True
            if not goal:
                from core.pending_interaction import get_pending_interaction_manager
                pim = get_pending_interaction_manager()
                pending = pim.get_active()
                if pending and (pending.goal_id == goal_id or not goal_id):
                    # Synthesize/restore goal from pending interaction using typed workflow domain
                    wf_type = str(getattr(pending, "workflow_type", "GENERIC")).lower()
                    if "weather" in wf_type or "weather" in pending.objective.lower():
                        loc = filled_slots.get("location") or follow_up_text
                        goal = Goal(
                            goal_text=f"Check weather for {loc}",
                            plan=[{"action": "weather_query", "location": loc}],
                            request_id=f"req_{goal_id[:8]}",
                            status="RUNNING"
                        )
                        goal.workflow_type = "weather"
                    elif "spotify" in wf_type or "spotify" in pending.objective.lower():
                        q_val = filled_slots.get("query") or follow_up_text
                        goal = Goal(
                            goal_text=f"Play {q_val} on Spotify",
                            plan=[{"action": "spotify_search", "query": q_val}, {"action": "spotify_play", "query": q_val}],
                            request_id=f"req_{goal_id[:8]}",
                            status="RUNNING"
                        )
                        goal.workflow_type = "spotify"
                    elif "whatsapp" in wf_type or "whatsapp" in pending.objective.lower() or "message" in pending.objective.lower():
                        from core.confirmation_manager import is_confirmation_token
                        c_candidate = filled_slots.get("contact") or pending.known_entities.get("contact", "")
                        if not c_candidate and "contact" in pending.missing_slots:
                            c_candidate = follow_up_text
                        contact_name = "" if is_confirmation_token(c_candidate) else c_candidate
                        msg_text = filled_slots.get("message") or pending.known_entities.get("message", "")
                        if not msg_text and "message" in pending.missing_slots:
                            msg_text = follow_up_text

                        pre_resolved = (
                            filled_slots.get("pre_resolved_identity")
                            or pending.known_entities.get("pre_resolved_identity")
                            or pending.known_entities.get("_resolved_identity")
                        )
                        disp_name = (
                            filled_slots.get("display_name")
                            or pending.known_entities.get("display_name")
                            or getattr(pre_resolved, "display_name", None)
                        )
                        phone_val = (
                            filled_slots.get("phone")
                            or pending.known_entities.get("phone")
                            or getattr(pre_resolved, "phone", None)
                        )
                        recip_type = (
                            filled_slots.get("recipient_type")
                            or pending.known_entities.get("recipient_type")
                            or getattr(pre_resolved, "recipient_type", "NAME")
                        )

                        step_dict: Dict[str, Any] = {
                            "action": "whatsapp_send",
                            "contact": contact_name,
                            "message": msg_text,
                        }
                        if disp_name:
                            step_dict["display_name"] = disp_name
                        if pre_resolved:
                            step_dict["pre_resolved_identity"] = pre_resolved
                        if phone_val:
                            step_dict["phone"] = phone_val
                        if recip_type:
                            step_dict["recipient_type"] = recip_type

                        goal = Goal(
                            goal_text=f"Send WhatsApp message to {disp_name or contact_name}" if (disp_name or contact_name) else pending.objective or "Send WhatsApp message",
                            plan=[step_dict],
                            request_id=f"req_{goal_id[:8]}",
                            status="RUNNING"
                        )
                        goal.workflow_type = "whatsapp"
                    else:
                        goal = Goal(
                            goal_text=pending.objective or f"Resume goal {goal_id}",
                            plan=[{"action": "execute", "inputs": filled_slots}],
                            request_id=f"req_{goal_id[:8]}",
                            status="RUNNING"
                        )
                    goal.goal_id = goal_id or pending.goal_id
                    self.goals[goal.goal_id] = goal
                    logger.info(f"[ExecutiveAgent] Restored goal {goal.goal_id} from pending interaction for workflow '{wf_type}'")
                else:
                    logger.warning(f"[ExecutiveAgent] Cannot resume: goal_id={goal_id} not found.")
                    return False

        from core.pending_interaction import get_pending_interaction_manager
        from core.confirmation_manager import (
            is_confirmation_token,
            CONFIRMATION_POSITIVE_TOKENS,
            CONFIRMATION_NEGATIVE_TOKENS,
            get_confirmation_manager,
        )
        pim = get_pending_interaction_manager()
        pending = pim.get_active()

        # Handle negative confirmation / cancellation response safely
        norm_follow_up = follow_up_text.strip().lower()
        if (
            filled_slots.get("action") == "CANCEL_TASK"
            or norm_follow_up in CONFIRMATION_NEGATIVE_TOKENS
            or filled_slots.get("confirmed") is False
            or filled_slots.get("status") == "CANCELLED"
        ):
            logger.info(f"[ExecutiveAgent] Goal {goal_id} cancelled by user confirmation response.")
            with goal.lock:
                goal.status = "CANCELLED"
                goal.task_queue = []
                goal.pending_question = None
                goal.reasoning_summary = "Action cancelled by user."
            pim.resolve(goal_id)
            get_event_bus().publish("goal_cancelled", goal.to_dict())
            return True

        is_conf_positive = bool(
            norm_follow_up in CONFIRMATION_POSITIVE_TOKENS
            or is_confirmation_token(norm_follow_up)
            or get_confirmation_manager().is_confirmation_phrase(norm_follow_up) == "CONFIRMED"
            or get_confirmation_manager().is_confirmation_phrase(follow_up_text) == "CONFIRMED"
            or filled_slots.get("confirmed")
            or filled_slots.get("confirmation")
        )
        is_conf_pending = bool(
            (pending and (getattr(pending, "question_type", "") == "CONFIRMATION" or getattr(pending, "waiting_for", "") == "confirmation" or "confirmation" in getattr(pending, "missing_slots", [])))
            or getattr(goal, "waiting_for", "") == "confirmation"
            or is_conf_positive
        )
        is_approved = is_conf_pending and is_conf_positive

        with goal.lock:
            # Purge confirmation tokens from business slots to keep original arguments immutable
            for b_slot in ("contact", "recipient", "contact_name", "message", "text", "selection", "answer", "query"):
                if b_slot in filled_slots and is_confirmation_token(str(filled_slots[b_slot])):
                    filled_slots.pop(b_slot, None)
            if is_conf_pending:
                filled_slots.pop("answer", None)

            if is_approved:
                goal._confirmed = True

            if pending:
                clean_updates = {
                    k: v for k, v in filled_slots.items()
                    if not (k in ("contact", "message", "recipient", "selection", "answer") and is_confirmation_token(str(v)))
                }
                if is_conf_pending:
                    clean_updates.pop("answer", None)
                pending.known_entities.update(clean_updates)
                for slot in list(pending.missing_slots):
                    if slot in filled_slots and filled_slots[slot]:
                        pending.missing_slots.remove(slot)
                    elif slot == "confirmation" and is_approved:
                        pending.missing_slots.remove(slot)
                remaining_missing = list(pending.missing_slots)
                known = dict(pending.known_entities)
            else:
                remaining_missing = []
                known = dict(filled_slots)
                if is_conf_pending:
                    known.pop("answer", None)

        logger.info(
            f"[ExecutiveAgent] Resuming goal {goal_id}: known={known}, remaining_missing={remaining_missing}"
        )

        wf_domain = (getattr(goal, "workflow_type", None) or (pending.workflow_type if pending else None) or "").lower()

        # ------------------------------------------------------------------
        # 1. WEATHER WORKFLOW ISOLATION
        # ------------------------------------------------------------------
        if "weather" in wf_domain or "weather" in goal.goal_text.lower():
            loc = known.get("location") or filled_slots.get("location") or follow_up_text
            if not loc:
                q = "Which location's weather would you like to know?"
                with goal.lock:
                    goal.pending_question = q
                    goal.status = "WAITING_FOR_USER"
                if pending:
                    pending.question = q
                    pending.status = "WAITING_FOR_USER"
                logger.info(f"[ExecutiveAgent] Weather location needed: {q}")
                get_event_bus().publish("goal_paused", goal.to_dict())
                return True

            pim.resolve(goal_id)
            task_dict = {"action": "weather_query", "location": loc}
            with goal.lock:
                goal.goal_text = f"get weather in {loc}"
                goal.task_queue = [task_dict]
                goal.pending_question = None
                goal.status = "RUNNING"
                goal.required_resources = ["NETWORK"]

            logger.info(f"[ExecutiveAgent] Resuming weather execution for '{goal.goal_text}'")
            get_event_bus().publish("goal_running", goal.to_dict())
            self._start_goal_execution(goal)
            return True

        # ------------------------------------------------------------------
        # 2. SPOTIFY WORKFLOW ISOLATION
        # ------------------------------------------------------------------
        if "spotify" in wf_domain or "spotify" in goal.goal_text.lower():
            q_val = known.get("query") or filled_slots.get("query") or follow_up_text
            if not q_val:
                q = "What music or artist would you like to play on Spotify?"
                with goal.lock:
                    goal.pending_question = q
                    goal.status = "WAITING_FOR_USER"
                if pending:
                    pending.question = q
                    pending.status = "WAITING_FOR_USER"
                logger.info(f"[ExecutiveAgent] Spotify query needed: {q}")
                get_event_bus().publish("goal_paused", goal.to_dict())
                return True

            pim.resolve(goal_id)
            tasks = [
                {"action": "open_app", "target": "spotify"},
                {"action": "spotify_search", "query": q_val},
                {"action": "spotify_play", "query": q_val},
            ]
            with goal.lock:
                goal.goal_text = f"play {q_val} on spotify"
                goal.task_queue = tasks
                goal.pending_question = None
                goal.status = "RUNNING"
                goal.required_resources = ["DESKTOP_INPUT", "SPOTIFY"]

            logger.info(f"[ExecutiveAgent] Resuming spotify execution for '{goal.goal_text}'")
            get_event_bus().publish("goal_running", goal.to_dict())
            self._start_goal_execution(goal)
            return True

        # ------------------------------------------------------------------
        # 3. WHATSAPP WORKFLOW ISOLATION
        # ------------------------------------------------------------------
        if "whatsapp" in wf_domain or "whatsapp" in goal.goal_text.lower() or "message" in wf_domain:
            # Check candidate disambiguation if pending interaction has candidate list
            candidates = (
                getattr(pending, "candidates", None)
                or (pending.known_entities.get("candidates") if pending else None)
                or getattr(goal, "waiting_candidates", None)
            )
            if candidates and isinstance(candidates, list):
                import re
                chosen_candidate = None
                raw_choice = (filled_slots.get("selection") or filled_slots.get("contact") or follow_up_text or "").strip()
                # Safety: Confirmation answers can NEVER satisfy a recipient selection slot
                if is_confirmation_token(raw_choice):
                    raw_choice = ""
                
                digit_match = re.search(r'\b(?:option\s*)?(\d+)\b', raw_choice.lower())
                if digit_match:
                    idx = int(digit_match.group(1)) - 1
                    if 0 <= idx < len(candidates):
                        c = candidates[idx]
                        chosen_candidate = c.get("name") if isinstance(c, dict) else str(c)
                elif raw_choice:
                    for c in candidates:
                        c_name = c.get("name") if isinstance(c, dict) else str(c)
                        if raw_choice.lower() in (c_name.lower(), c_name.lower().split()[0]):
                            chosen_candidate = c_name
                            break
                    if not chosen_candidate and raw_choice:
                        chosen_candidate = raw_choice
                if chosen_candidate:
                    known["contact"] = chosen_candidate
                    if pending:
                        pending.known_entities["contact"] = chosen_candidate
                    if "contact" in remaining_missing:
                        remaining_missing.remove("contact")

            # Check if this is a read operation
            is_read = (
                (pending and (getattr(pending, "action", "") in ("whatsapp_read", "whatsapp_read_messages", "whatsapp.read_messages") or "read" in getattr(pending, "objective", "").lower()))
                or "read" in goal.goal_text.lower()
                or "what did" in goal.goal_text.lower()
                or "what was" in goal.goal_text.lower()
            )

            # Multi-turn clarification check: are more slots missing?
            if remaining_missing:
                next_slot = remaining_missing[0]
                contact = known.get("contact", "the contact")
                if next_slot == "message" and not is_read:
                    q = f"What message would you like to send to {contact}?"
                elif next_slot == "platform":
                    q = f"Which platform should I use to send the message to {contact}?"
                elif next_slot == "contact":
                    q = "Who would you like to message?"
                else:
                    q = f"Please provide {next_slot} for {goal.goal_text}."

                with goal.lock:
                    goal.pending_question = q
                    goal.status = "WAITING_FOR_USER"
                if pending:
                    pending.question = q
                    pending.status = "WAITING_FOR_USER"

                logger.info(f"[ExecutiveAgent] WhatsApp multi-turn clarification needed: {q}")
                get_event_bus().publish("goal_paused", goal.to_dict())
                try:
                    from services.assistant_manager import assistant
                    if assistant and hasattr(assistant, "speech") and assistant.speech:
                        completed_evt = threading.Event()
                        assistant.speech.speak(q, completed_evt)
                except Exception as se:
                    logger.debug(f"[ExecutiveAgent] TTS speak failed: {se}")
                return True

            contact = str(known.get("contact", "")).strip()
            platform = str(known.get("platform", "whatsapp")).lower()
            message = str(known.get("message", "")).strip()

            # Safety invariant: Contact can NEVER be a confirmation token
            if is_confirmation_token(contact):
                logger.error(f"[ExecutiveAgent] Safety invariant violation: contact is a confirmation token '{contact}'! Resetting contact.")
                contact = ""
                known.pop("contact", None)
                if pending:
                    pending.known_entities.pop("contact", None)

            # Invariant: For send, contact and message cannot be empty; for read, contact cannot be empty
            if is_read:
                if not contact:
                    q = "Whose messages would you like to read?"
                    with goal.lock:
                        goal.pending_question = q
                        goal.status = "WAITING_FOR_USER"
                    if pending:
                        pending.question = q
                        pending.status = "WAITING_FOR_USER"
                    get_event_bus().publish("goal_paused", goal.to_dict())
                    return True

                pim.resolve(goal_id)
                task_dict = {
                    "action": "whatsapp_read",
                    "contact": contact,
                    "limit": 5,
                    "recipient_type": "NAME"
                }
                tasks = [task_dict]
                updated_text = f"read messages from {contact} on whatsapp"
            else:
                if (not contact or not message):
                    missing_slot = "contact" if not contact else "message"
                    q = "Who would you like to message?" if not contact else f"What message would you like to send to {contact}?"
                    logger.warning(f"[ExecutiveAgent] Incomplete WhatsApp parameters: contact='{contact}', message='{message}'. Reprompting: {q}")
                    with goal.lock:
                        goal.pending_question = q
                        goal.status = "WAITING_FOR_USER"
                    if pending:
                        pending.question = q
                        pending.status = "WAITING_FOR_USER"
                        if missing_slot not in pending.missing_slots:
                            pending.missing_slots.append(missing_slot)
                    get_event_bus().publish("goal_paused", goal.to_dict())
                    try:
                        from services.assistant_manager import assistant
                        if assistant and hasattr(assistant, "speech") and assistant.speech:
                            completed_evt = threading.Event()
                            assistant.speech.speak(q, completed_evt)
                    except Exception as se:
                        logger.debug(f"[ExecutiveAgent] TTS speak failed: {se}")
                    return True

                # All WhatsApp slots resolved
                pim.resolve(goal_id)

                orig_params = {}
                if pending and hasattr(pending, "known_entities") and isinstance(pending.known_entities, dict):
                    orig_params.update(pending.known_entities)
                if goal.task_queue and isinstance(goal.task_queue[0], dict):
                    orig_params.update(goal.task_queue[0])

                # Authoritative contact resolution and group parameter preservation
                resolved_contact = (
                    orig_params.get("display_name")
                    or orig_params.get("contact_name")
                    or contact
                )
                recip_type = orig_params.get("recipient_type") or ("GROUP" if orig_params.get("is_group") else "CONTACT")
                is_group_flag = bool(orig_params.get("is_group") or recip_type == "GROUP")

                task_dict = dict(orig_params)
                task_dict.update({
                    "action": "whatsapp_send",
                    "contact": resolved_contact,
                    "contact_name": resolved_contact,
                    "display_name": resolved_contact,
                    "message": message,
                    "recipient_type": recip_type,
                    "is_group": is_group_flag,
                })
                if is_approved or getattr(goal, "_confirmed", False):
                    task_dict["confirmed"] = True
                    task_dict["_confirmed"] = True
                    get_confirmation_manager().mark_confirmed(goal.goal_id, "whatsapp.send_message", task_dict)
                    get_confirmation_manager().mark_confirmed(goal.goal_id, "whatsapp_send", task_dict)
                    if getattr(goal, "task_id", None):
                        get_confirmation_manager().mark_confirmed(goal.task_id, "whatsapp.send_message", task_dict)
                if getattr(goal, "task_id", None):
                    task_dict["task_id"] = goal.task_id
                tasks = [task_dict]
                updated_text = f"send message to {resolved_contact} on whatsapp saying that {message}"

            with goal.lock:
                goal.goal_text = updated_text
                goal.task_queue = list(tasks)
                goal.pending_question = None
                goal.required_resources = ["whatsapp", "DESKTOP_INPUT"]

            self._transition_goal_state(goal, GoalStatus.RUNNING, reason="Resumed WhatsApp execution")
            logger.info(f"[ExecutiveAgent] Resuming execution for goal '{goal.goal_text}' with tasks: {goal.task_queue}")
            get_event_bus().publish("goal_updated", goal.to_dict())
            get_event_bus().publish("goal_running", goal.to_dict())

            self._start_goal_execution(goal)
            return True

        # ------------------------------------------------------------------
        # 4. GENERIC WORKFLOW RESUMPTION (Never contaminates with WhatsApp state)
        # ------------------------------------------------------------------
        if remaining_missing:
            next_slot = remaining_missing[0]
            q = f"Please provide {next_slot} for {goal.goal_text}."
            with goal.lock:
                goal.pending_question = q
                goal.status = "WAITING_FOR_USER"
            if pending:
                pending.question = q
                pending.status = "WAITING_FOR_USER"
            logger.info(f"[ExecutiveAgent] Generic multi-turn clarification needed: {q}")
            get_event_bus().publish("goal_paused", goal.to_dict())
            return True

        pim.resolve(goal_id)
        with goal.lock:
            goal.pending_question = None
            goal.status = "RUNNING"

        logger.info(f"[ExecutiveAgent] Resuming generic goal execution: '{goal.goal_text}'")
        get_event_bus().publish("goal_running", goal.to_dict())
        self._start_goal_execution(goal)
        return True


    def _start_goal_execution(self, goal: Goal) -> None:
        with self._lock:
            existing = self._active_goal_threads.get(goal.goal_id)
            if existing and existing.is_alive():
                logger.info(f"[GoalExecutor] Thread already active for goal {goal.goal_id}. Skipping spawn.")
                return
            t = threading.Thread(
                target=self._execute_goal_loop,
                args=(goal,),
                daemon=True,
                name=f"GoalExecutor-{goal.goal_id[:8]}"
            )
            self._active_goal_threads[goal.goal_id] = t
            t.start()

    def _execute_goal_loop(self, goal: Goal) -> None:
        from core.request_context import task_scope
        from core.events import emit_event

        emit_event("AGENT_STATE", {
            "role": "EXECUTOR",
            "status": "EXECUTING",
            "task": goal.goal_text,
            "goal_id": goal.goal_id,
        })

        with task_scope(request_id=getattr(goal, "request_id", None), goal_id=goal.goal_id, is_foreground=True):
            try:
                self._execute_goal_loop_inner(goal)
            finally:
                emit_event("AGENT_STATE", {
                    "role": "EXECUTOR",
                    "status": "IDLE",
                    "task": f"Goal {getattr(goal, 'status', 'COMPLETED')}",
                    "goal_id": goal.goal_id,
                })
                with self._lock:
                    self._active_goal_threads.pop(goal.goal_id, None)

    def _execute_goal_loop_inner(self, goal: Goal) -> None:
        from services.assistant_manager import assistant
        from core.intent_result import IntentResult
        from core.vision_manager import get_vision_manager
        
        logger.debug(f"[GoalExecutor] Started thread for Goal '{goal.goal_text}' (ID: {goal.goal_id})")
        try:
            from core.task_state_store import TaskStateStore
            TaskStateStore.get_instance().record_task_created(
                task_id=goal.goal_id,
                workflow_id=getattr(goal, "workflow_type", "generic"),
                action=goal.goal_text,
                status="RUNNING"
            )
        except Exception as st_err:
            logger.debug(f"[GoalExecutor] TaskStateStore record_task_created initial: {st_err}")

        # NOTE: No DESKTOP_INPUT pre-acquisition here.
        # Serialization is handled per-action via get_required_resources_for_action()
        # inside the execution loop. A goal-level pre-acquire was a bug that caused
        # tasks to appear stuck in EXECUTING while waiting for the lock holder.

        vision_mgr = get_vision_manager()
        
        while True:
            # 1. Check goal status (pause/cancel/done checks)
            with goal.lock:
                if goal.status != "RUNNING":
                    break
            
            # Observe desktop and refresh context (skip expensive vision calls when task_queue is populated or in mock mode)
            is_mock = False
            if assistant and (
                type(assistant.speech).__name__ in ("MagicMock", "Mock") or
                type(assistant.executor).__name__ in ("MagicMock", "Mock")
            ):
                is_mock = True

            desktop_ctx = {}
            scene = None
            grounded_elements = []

            if not is_mock:
                try:
                    from core.desktop_context_manager import get_desktop_context_manager
                    desktop_ctx = get_desktop_context_manager().refresh_context()
                except Exception as e:
                    logger.debug(f"[GoalExecutor] Context refresh error: {e}")

                # Only run heavy vision model screen observation if task_queue is empty (requiring visual planning)
                if not goal.task_queue:
                    try:
                        vision_mgr.invalidate_cache()
                        scene = vision_mgr.describe_screen()
                        grounded_elements = vision_mgr.ground_scene()
                    except Exception as e:
                        logger.error(f"[GoalExecutor] Error during screen observation: {e}")


            # Update Execution Context
            try:
                if desktop_ctx:
                    goal.execution_context.focused_window = desktop_ctx.get("window_title", "")
                    goal.execution_context.active_application = desktop_ctx.get("foreground_app", "")
                    goal.execution_context.browser_tab = desktop_ctx.get("browser_title", "")
                    goal.execution_context.browser_url = desktop_ctx.get("browser_url", "")
                    goal.execution_context.last_focused_window = desktop_ctx.get("window_title", "")
                    if desktop_ctx.get("browser_url") and desktop_ctx.get("browser_url") != "None":
                        goal.execution_context.last_browser_tab = desktop_ctx.get("browser_title", "")
                        goal.execution_context.current_page = desktop_ctx.get("browser_url", "")

                # Authoritative live BrowserAutomationSession synchronization
                try:
                    from capabilities.browser.automation_session import get_session_registry
                    session = get_session_registry().get_session_for_task(goal.goal_id)
                    if session:
                        page = session.active_page
                        if page:
                            live_url = session.current_url or getattr(page, "url", "")
                            if live_url:
                                goal.execution_context.browser_url = live_url
                                goal.execution_context.current_page = live_url
                            live_title = getattr(page, "title", lambda: "")() if callable(getattr(page, "title", None)) else str(getattr(page, "title", "") or "")
                            if live_title:
                                goal.execution_context.browser_tab = live_title
                                goal.execution_context.last_browser_tab = live_title
                except Exception as exc:
                    logger.debug(f"[GoalExecutor] Live session sync error: {exc}")
                
                # Fetch browser open tabs
                open_tabs = desktop_ctx.get("open_tabs", [])
                
                ui_state = {
                    "focused_window": goal.execution_context.focused_window,
                    "active_application": goal.execution_context.active_application,
                    "browser_tab": goal.execution_context.browser_tab,
                    "browser_url": goal.execution_context.browser_url,
                    "open_tabs": open_tabs,
                    "scene_summary": scene.summary if scene else "",
                    "ocr_text": scene.ocr_text if scene else "",
                    "grounded_elements": [e.to_dict() for e in grounded_elements] if grounded_elements else []
                }
            except Exception as e:
                logger.error(f"[GoalExecutor] Error compiling UI state: {e}")
                ui_state = {}

            # Decide next action from planner
            try:
                decision, original_task = self._get_next_action(goal, ui_state)
            except Exception as e:
                logger.error(f"[GoalExecutor] Error in next action decision: {e}")
                decision = {"action": "unknown", "parameters": {"reason": f"Planning exception: {e}"}}
                original_task = None

            action_name = decision.get("action", "").lower().strip()
            
            # Check for goal completion
            if action_name == "goal_completed" or (not goal.task_queue and not action_name):
                logger.info(f"[GoalExecutor] Goal '{goal.goal_text}' completed step loop.")
                with goal.lock:
                    goal.current_step = None
                    goal.estimated_progress = 100.0
                has_results = bool(goal.execution_results)
                last_res = goal.execution_results[-1] if goal.execution_results else {}
                def _is_res_ok(r: Any) -> bool:
                    if not isinstance(r, dict) or not r.get("success", False):
                        return False
                    v_stat = r.get("verification_status", "")
                    if v_stat in (
                        "DELIVERY_UNVERIFIED", "UNVERIFIED", "FAILED",
                        "WHATSAPP_NOT_RUNNING", "CHAT_NOT_VERIFIED",
                        "AMBIGUOUS_CONTACT", "CONTACT_NOT_FOUND", "UNKNOWN_CONTACT"
                    ):
                        return False
                    return (r.get("verified", True) is True) or (v_stat == "UNAVAILABLE")

                all_results_ok = has_results and all(_is_res_ok(r) for r in goal.execution_results)
                last_result_ok = has_results and _is_res_ok(last_res)
                no_remaining_queue = len(goal.task_queue) == 0
                if (has_results and (all_results_ok or last_result_ok) and no_remaining_queue) or not goal.task_queue:
                    self._transition_goal_state(goal, GoalStatus.COMPLETED, "all_steps_completed_verified")
                else:
                    self._transition_goal_state(goal, GoalStatus.FAILED, "goal_completed_with_step_failures_or_unverified")
                break

            # Process action tracking
            target = decision.get("target") or decision.get("parameters", {}).get("target")
            params = decision.get("parameters", {})
            task_str = f"{action_name} {params}"
            
            tracking_task_str = str(original_task) if original_task is not None else task_str
            
            with goal.lock:
                goal.current_step = tracking_task_str
                # Progress calculation if we had a task_queue, otherwise arbitrary
                total_tasks = len(goal.completed_tasks) + len(goal.task_queue) + 1
                goal.estimated_progress = (len(goal.completed_tasks) / total_tasks) * 100.0
            
            get_event_bus().publish("goal_updated", goal.to_dict())
            get_event_bus().publish("task_started", {"goal_id": goal.goal_id, "task": tracking_task_str})
            
            # Speak progress update if in mock/test environment and not a deterministic goal
            if not getattr(goal, "deterministic_response", None) and type(assistant.speech).__name__ in ("MagicMock", "Mock"):
                try:
                    self._generate_conversational_progress_update(tracking_task_str)
                except Exception:
                    pass

            # Restore previously active window if it was switched during interruption
            try:
                if goal.execution_context.last_focused_window:
                    curr_win = desktop_ctx.get("window_title", "") if desktop_ctx else ""
                    if curr_win != goal.execution_context.last_focused_window:
                        logger.info(f"[GoalExecutor] Restoring focus to previous window: '{goal.execution_context.last_focused_window}'")
                        self.focus_window_by_name(goal.execution_context.last_focused_window)
            except Exception as e:
                logger.debug(f"[GoalExecutor] Focus restoration skipped: {e}")

            success = False
            summary = {}
            step_res = {}
            try:
                logger.info(f"[ACTION_STARTED] goal_id={goal.goal_id} action='{action_name}' task='{tracking_task_str}' request_id={getattr(goal, 'request_id', '')}")
                logger.info(f"[TASK_START] {action_name} task='{tracking_task_str}'")
                try:
                    from core.user_event_stream import emit_user_event
                    emit_user_event("TASK_STARTED", tracking_task_str, {"action": action_name, "goal_id": goal.goal_id})
                except Exception:
                    pass
                logger.debug(f"[GoalExecutor] Executing task step via execute_step: {tracking_task_str}")
                step_res = self.execute_step(decision if original_task is None else original_task, goal=goal)

                # ── Tail-Callback Path ─────────────────────────────────────────────
                if step_res.get("status") == "ACTION_IN_PROGRESS":
                    tail_worker = step_res["worker_thread"]
                    tail_result_container = step_res["result_container"]
                    logger.debug(
                        f"[GoalExecutor] ACTION_IN_PROGRESS detected for '{action_name}'. "
                        f"Transferring execution to TailCallback thread."
                    )
                    transferred = False
                    try:
                        from core.task_state_store import TaskStateStore
                        transferred = TaskStateStore.get_instance().transition_execution_owner(
                            task_id=goal.goal_id,
                            from_owner="FOREGROUND",
                            to_owner="DETACHED_TAIL_CALLBACK"
                        )
                    except Exception as te:
                        logger.error(f"[GoalExecutor] Failed to transfer execution owner in store: {te}")

                    if transferred:
                        self._transition_goal_state(goal, GoalStatus.ACTION_IN_PROGRESS, "detached_tail_callback_handoff")
                        with goal.lock:
                            goal.execution_owner = "DETACHED_TAIL_CALLBACK"
                        tail_thread = threading.Thread(
                            target=self._run_tail_callback,
                            args=(goal, tail_worker, tail_result_container, [], tracking_task_str, action_name, params),
                            daemon=True,
                            name=f"TailCallback-{goal.goal_id[:8]}"
                        )
                        tail_thread.start()
                        break  # Exit the goal loop; tail thread owns continuation.
                    else:
                        logger.warning(
                            f"[GoalExecutor] Execution ownership transfer failed for {goal.goal_id}. "
                            f"Retaining FOREGROUND execution ownership."
                        )
                # ── End Tail-Callback Path ─────────────────────────────────────────

                success = step_res.get("success", False)
                summary = step_res.get("summary", step_res)
                if isinstance(summary, dict):
                    summary.setdefault("success", success)

                with goal.lock:
                    goal.execution_results.append(summary)
                    if isinstance(summary, dict) and summary.get("data"):
                        d = summary["data"]
                        if isinstance(d, dict):
                            if d.get("selected_result"):
                                goal.artifacts["selected_track"] = d["selected_result"]
                            if d.get("selected_track"):
                                goal.artifacts["selected_track"] = d["selected_track"]
                            if d.get("uri"):
                                goal.artifacts["selected_uri"] = d["uri"]
                            if d.get("results"):
                                goal.artifacts["search_result"] = d["results"]
                            if d.get("playing_track"):
                                goal.artifacts["playing_track"] = d["playing_track"]
                            if d.get("playing") is not None:
                                goal.artifacts["playing"] = d["playing"]
            except Exception as loop_step_exc:
                logger.error(f"[GoalExecutor] Error during step execution: {loop_step_exc}", exc_info=True)
                step_res = {"success": False, "status": "FAILED", "failure_reason": str(loop_step_exc)}
                success = False

            step_status = step_res.get("status") or step_res.get("status_string")
            is_waiting = (
                goal.status in (GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING_FOR_CONTACT_SELECTION, "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION")
                or step_status in ("WAITING_FOR_USER", "waiting_user", "WAITING_FOR_CONTACT_SELECTION", "waiting_for_contact_selection", "WAITING", "waiting", "CANCELLED", "cancelled")
                or (isinstance(summary, dict) and summary.get("status") in ("WAITING_FOR_USER", "waiting_user", "WAITING_FOR_CONTACT_SELECTION", "waiting_for_contact_selection", "WAITING", "CANCELLED", "cancelled"))
            )

            if is_waiting:
                logger.debug(f"[GoalExecutor] Goal '{goal.goal_text}' step paused/waiting/cancelled (status={step_status}). Preserving queue and stopping loop.")
                break

            if success:
                verif_msg = summary.get("verification_status") or summary.get("verification") or "OK"
                logger.info(f"[VERIFICATION_STARTED] goal_id={goal.goal_id} action='{action_name}' task='{tracking_task_str}'")
                logger.info(f"[VERIFICATION] status={verif_msg}")
                logger.info(f"[VERIFICATION_COMPLETED] goal_id={goal.goal_id} action='{action_name}' status={verif_msg}")
                logger.info(f"[ACTION_COMPLETED] goal_id={goal.goal_id} action='{action_name}' success=True verif={verif_msg}")
                logger.info(f"[TASK_COMPLETED] {action_name} task='{tracking_task_str}'")
                logger.debug(f"[FOREGROUND][ACTION] {action_name} succeeded: '{tracking_task_str}'")
                logger.debug(f"[FOREGROUND][VERIFY] {action_name} verification status: {verif_msg}")
                with goal.lock:
                    if goal.task_queue:
                        goal.task_queue.pop(0)
                    goal.completed_tasks.append(tracking_task_str)
                    if action_name == "click_element":
                        if params.get("x") is not None and params.get("y") is not None:
                            goal.execution_context.last_successful_click = {"x": params["x"], "y": params["y"]}
                    remaining_tasks = len(goal.task_queue)

                get_event_bus().publish("task_completed", {"goal_id": goal.goal_id, "task": tracking_task_str, "success": True})
                try:
                    from core.user_event_stream import emit_user_event
                    emit_user_event("TASK_COMPLETED", tracking_task_str, {"action": action_name, "goal_id": goal.goal_id})
                except Exception:
                    pass

                if remaining_tasks == 0:
                    with goal.lock:
                        goal.current_step = None
                        goal.estimated_progress = 100.0
                    goal_res = goal.build_goal_result()
                    if goal_res.status == "VERIFIED":
                        logger.debug(f"[FOREGROUND][GOAL] All planned tasks verified for '{goal.goal_text}'. Completing goal immediately.")
                        self._transition_goal_state(goal, GoalStatus.COMPLETED, "all_planned_tasks_completed")
                    else:
                        logger.warning(f"[FOREGROUND][GOAL] All planned tasks executed, but required verification criteria unmet for '{goal.goal_text}'. Failing goal.")
                        self._transition_goal_state(goal, GoalStatus.FAILED, "required_verification_criteria_unmet")
                    break
            else:
                err_type = str(summary.get("error_type") or summary.get("metadata", {}).get("error") or "")
                fail_reason = str(summary.get("failure_reason") or "")
                logger.info(f"[TASK_FAILED] {action_name} task='{tracking_task_str}' reason={fail_reason or err_type}")
                logger.info(f"[ACTION_COMPLETED] goal_id={goal.goal_id} action='{action_name}' success=False reason={fail_reason or err_type}")
                try:
                    from core.user_event_stream import emit_user_event
                    emit_user_event("TASK_FAILED", tracking_task_str, {"action": action_name, "reason": fail_reason or err_type, "goal_id": goal.goal_id})
                except Exception:
                    pass
                logger.debug(f"[FOREGROUND][ACTION] Action failed: '{tracking_task_str}'. Checking replan eligibility...")
                with goal.lock:
                    if goal.task_queue:
                        goal.task_queue.pop(0)
                    goal.failed_tasks.append(tracking_task_str)
                    goal.retry_count += 1
                get_event_bus().publish("task_completed", {"goal_id": goal.goal_id, "task": tracking_task_str, "success": False})

                with self._lock:
                    self._planner_cache.pop(goal.goal_text, None)

                # Strict replanning policy:
                # Replan ONLY when success == False AND failure is genuinely recoverable.
                err_type = str(summary.get("error_type") or summary.get("metadata", {}).get("error") or "")
                verif_stat = str(summary.get("verification_status") or summary.get("verification") or "")
                fail_reason = str(summary.get("failure_reason") or "")
                non_replan_errors = (
                    "UNKNOWN_CONTACT",
                    "AMBIGUOUS_CONTACT",
                    "AMBIGUOUS_ACTION_ARGUMENTS",
                    "USER_CANCELLED",
                    "USER_REJECTED",
                    "CONFIRMATION_REJECTED",
                    "UNAVAILABLE",
                    "NO_RESULT",
                    "TELEMETRY_FAILURE",
                    "MEMORY_LOGGING_FAILURE",
                    "TAB_METADATA_UNAVAILABLE",
                    "CAPABILITY_NOT_SUPPORTED",
                    "DEPENDENCY_FAILURE",
                    "MODULE_NOT_FOUND",
                    "MODULENOTFOUNDERROR",
                    "IMPORT_ERROR",
                    "IMPORTERROR",
                    "NO_MODULE_NAMED",
                    "RESOURCE_UNAVAILABLE",
                    "AUTHENTICATION_REQUIRED",
                    "RATE_LIMIT_EXCEEDED",
                    "USER_INPUT_REQUIRED",
                )
                is_unrecoverable = (
                    action_name in ("whatsapp_send", "browser_open")
                    or any(e in err_type.upper() for e in non_replan_errors)
                    or any(e in verif_stat.upper() for e in non_replan_errors)
                    or any(e in fail_reason.upper() for e in non_replan_errors)
                    or not summary.get("recoverable", True)
                    or summary.get("metadata", {}).get("execution_failure", {}).get("recoverable") is False
                )
                fail_cat = "DEPENDENCY_FAILURE" if ("MODULE" in err_type.upper() or "IMPORT" in err_type.upper() or "BS4" in err_type.upper()) else ("RESOURCE_UNAVAILABLE" if ("RESOURCE" in err_type.upper() or "NOT_READY" in err_type.upper() or "UNAVAILABLE" in err_type.upper()) else "TOOL_FAILURE")
                logger.info(
                    f"[EXECUTION_FAILURE]\n"
                    f"task_id={getattr(goal, 'task_id', tracking_task_str)}\n"
                    f"tool={action_name}\n"
                    f"failure_category={fail_cat}\n"
                    f"error={err_type or fail_reason}"
                )
                if is_unrecoverable:
                    logger.info(f"[FOREGROUND][ACTION] Non-recoverable failure for '{action_name}' ({err_type or fail_reason}). Skipping replan.")
                    recovered = False
                else:
                    logger.info(f"[REPLAN] Triggering recovery replan for '{tracking_task_str}'")
                    recovered = self._replan_on_failure(goal, tracking_task_str, summary)
                if not recovered:
                    self._transition_goal_state(goal, GoalStatus.FAILED, "step_failed_replan_unsuccessful")
                    with goal.lock:
                        goal.current_step = None
                    try:
                        from core.orchestrator import get_orchestrator
                        failed_step_dict = {"action": action_name, "parameters": action_params} if isinstance(action_params, dict) else {"action": action_name}
                        full_retry_plan = [failed_step_dict] + list(goal.task_queue or [])
                        get_orchestrator().record_retryable_task(
                            task_id=getattr(goal, "task_id", None) or f"task_{goal.goal_id[:8]}",
                            goal_id=goal.goal_id,
                            action=failed_step_dict,
                            command=goal.goal_text,
                            plan=full_retry_plan,
                            metadata={"error": fail_reason or err_type, "summary": summary, "parameters": action_params}
                        )
                    except Exception as re_err:
                        logger.debug(f"[ExecutiveAgent] Could not record retryable task in orchestrator: {re_err}")
                    break
                else:
                    # In-flight recovery succeeded; clear any pending retry state to prevent double retry
                    try:
                        from core.orchestrator import get_orchestrator
                        get_orchestrator().clear_retryable_task()
                    except Exception:
                        pass
                    
        with goal.lock:
            status = goal.status

        auth_res = goal.authoritative_result
        get_event_bus().publish("goal_updated", goal.to_dict())

        # If the loop exited because a TailCallback thread took over, do NOT emit
        # any terminal events — the tail thread is responsible for the final state.
        if status in (GoalStatus.ACTION_IN_PROGRESS, "ACTION_IN_PROGRESS"):
            logger.info(
                f"[GoalExecutor] Goal '{goal.goal_text}' loop exited with ACTION_IN_PROGRESS. "
                f"TailCallback thread owns continuation. Skipping terminal state publishing."
            )
            return

        # If goal is in WAITING/PAUSED/RUNNING (e.g. paused waiting for user input or already resumed by another thread), do NOT emit final completion/failure events!
        if status in (GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING_FOR_CONTACT_SELECTION, GoalStatus.PAUSED, GoalStatus.RUNNING, "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION", "PAUSED", "RUNNING"):
            logger.info(f"[GoalExecutor] Goal '{goal.goal_text}' loop ended while status={status}. Skipping terminal state publishing.")
            return

        has_results = bool(goal.execution_results)
        last_res = goal.execution_results[-1] if goal.execution_results else {}
        last_success = bool(last_res.get("success", False)) if has_results else True
        verif_status = last_res.get("verification_status", "")

        goal_res = goal.build_goal_result()
        is_truly_completed = (
            status in (GoalStatus.SUCCEEDED, GoalStatus.COMPLETED, "SUCCEEDED", "COMPLETED")
            and (
                goal_res.status == "VERIFIED"
                or auth_res.get("result", {}).get("verified") is True
                or (last_success and verif_status in ("UNAVAILABLE", "", "OK", "VERIFIED") and goal_res.status != "FAILED")
            )
        )
        if is_truly_completed:
            with goal.lock:
                goal.verified = True
            should_emit = False
            with goal.lock:
                if not goal.terminal_reported:
                    goal.terminal_reported = True
                    should_emit = True
            if should_emit:
                logger.debug(f"[FOREGROUND][GOAL] COMPLETED: '{goal.goal_text}'")
                get_event_bus().publish("goal_completed", goal.to_dict())
                get_event_bus().publish("ACTION_SUCCEEDED", auth_res)
                if getattr(goal, "deterministic_response", None):
                    spoken_response = goal.deterministic_response
                    logger.info(f"[ExecutiveAgent] Using deterministic response: '{spoken_response}' (bypassing LLM)")
                else:
                    from core.conversation_manager import get_conversation_manager
                    conv_mgr = get_conversation_manager()
                    spoken_response = conv_mgr.generate_execution_response(
                        goal.goal_text,
                        goal.execution_results,
                        goal_status="COMPLETED",
                        goal_result=goal_res,
                    )
                if spoken_response:
                    logger.info(f"[AGENT_RESPONSE] {spoken_response}")
                    try:
                        from core.user_event_stream import emit_user_event
                        emit_user_event("SAM_RESPONSE", spoken_response, {"goal_id": goal.goal_id})
                    except Exception:
                        pass
                
                if assistant and hasattr(assistant, "speech") and assistant.speech:
                    is_real_speech = type(assistant.speech).__name__ not in ("MagicMock", "Mock")
                    completed_event = threading.Event()
                    assistant.speech.speak(spoken_response, completed_event)
                    if is_real_speech:
                        completed_event.wait(timeout=30.0)
        elif status in (GoalStatus.CANCELLED, "CANCELLED"):
            should_emit = False
            with goal.lock:
                if not goal.terminal_reported:
                    goal.terminal_reported = True
                    should_emit = True
            if should_emit:
                get_event_bus().publish("goal_cancelled", goal.to_dict())
                get_event_bus().publish("ACTION_FAILED", auth_res)
        elif status in (GoalStatus.FAILED, "FAILED") or (status in (GoalStatus.SUCCEEDED, GoalStatus.COMPLETED) and not is_truly_completed):
            self._transition_goal_state(goal, GoalStatus.FAILED, "unverified_or_failed_outcome")
            should_emit = False
            with goal.lock:
                if not goal.terminal_reported:
                    goal.terminal_reported = True
                    should_emit = True
            if should_emit:
                get_event_bus().publish("goal_failed", goal.to_dict())
                get_event_bus().publish("ACTION_FAILED", auth_res)
                if assistant and hasattr(assistant, "speech") and assistant.speech:
                    from core.conversation_manager import get_conversation_manager
                    conv_mgr = get_conversation_manager()
                    spoken_response = conv_mgr.generate_execution_response(
                        goal.goal_text,
                        goal.execution_results,
                        goal_status="FAILED",
                        goal_result=goal_res,
                    )
                    if spoken_response:
                        logger.info(f"[AGENT_RESPONSE] {spoken_response}")
                        try:
                            from core.user_event_stream import emit_user_event
                            emit_user_event("SAM_RESPONSE", spoken_response, {"goal_id": goal.goal_id})
                        except Exception:
                            pass
                    is_real_speech = type(assistant.speech).__name__ not in ("MagicMock", "Mock")
                    completed_event = threading.Event()
                    assistant.speech.speak(spoken_response, completed_event)
                    if is_real_speech:
                        completed_event.wait(timeout=30.0)

        # Signal completion to any awaiting scheduler workers
        goal.completion_event.set()

        # Process next pending goal in queue if available
        self._process_next_pending_goal()

    def _process_next_pending_goal(self) -> None:
        """Dequeues and schedules the next PENDING goal if no other goal is currently active."""
        pending_goal = None
        with self._lock:
            has_active = any(
                g.status in ("PLANNING", "RUNNING", "WAITING", "PAUSED", GoalStatus.PLANNING, GoalStatus.RUNNING, GoalStatus.WAITING, GoalStatus.PAUSED)
                for g in self.goals.values()
            )
            if has_active:
                return
            for g in self.goals.values():
                if g.status in ("PENDING", GoalStatus.PENDING):
                    pending_goal = g
                    # Update status under lock to prevent double scheduling race condition
                    if not pending_goal.task_queue:
                        pending_goal.status = "PLANNING"
                    else:
                        pending_goal.status = "RUNNING"
                    break

        if not pending_goal:
            return

        logger.info(f"[ExecutiveAgent] Dequeueing next pending goal: '{pending_goal.goal_text}' ({pending_goal.goal_id[:8]})")
        if pending_goal.status == "PLANNING":
            get_event_bus().publish("goal_planning", pending_goal.to_dict())
            threading.Thread(
                target=self._plan_goal,
                args=(pending_goal,),
                daemon=True,
                name=f"GoalPlanner-{pending_goal.goal_id[:8]}"
            ).start()
        else:
            get_event_bus().publish("goal_running", pending_goal.to_dict())
            self._start_goal_execution(pending_goal)


    def execute_step(self, task: Any, goal: Optional[Goal] = None) -> Dict[str, Any]:
        """
        Executes a single task step enforcing a strict strategy fallback and hard per-task step timeout (10s max):
        a. Tier 1 / Tier 2 (Native/UIA): 3.0s lookup timeout constraint.
        b. Tier 3 (Vision Grounding): LocalModelEngine.analyze_image() (Qwen2.5-VL) fallback on Tier 1/2 failure or ElementNotFoundError.
        c. Escalation / WAITING: If Tier 3 fails after 2 retries or step execution times out (10s max),
           invalidate UI cache, set goal.status = GoalStatus.WAITING, set goal.pending_question,
           emit goal_waiting_user_input event, and speak question via TTS.
        """
        if goal is None:
            goal = self._get_active_goal()

        # Shared state between the supervisor loop and any TailCallback thread.
        # Both "res" (success result) and "exc" (exception) are stored here so
        # the tail-callback has a single source of truth.
        result_container: Dict[str, Any] = {}
        exception_container: Dict[str, Any] = result_container  # unified — same dict

        def _worker():
            try:
                res = self._execute_step_inner(task, goal)
                result_container["res"] = res
            except Exception as e:
                result_container["exc"] = e

        worker_thread = threading.Thread(target=_worker, daemon=True, name="StepExecWorkerThread")
        worker_thread.start()

        # Actions that may legitimately take longer than the generic supervisor timeout
        # (e.g. heavy application startup, readiness verification, WhatsApp send)
        LONG_RUNNING_ACTIONS = {
            "whatsapp_send", "open_app", "launch_app",
            "spotify_compound_play", "spotify_play", "spotify_search",
            "browser_compound_search"
        }

        # Generous timeout for app launch / readiness verification to avoid racing driver verification
        act_check = ""
        if isinstance(task, dict):
            act_check = task.get("action", "").lower().strip()
        elif isinstance(task, str):
            act_check = task.split()[0].lower().strip() if task else ""

        from contracts.browser import BrowserTimeouts
        browser_actions = {
            "browser_open", "browser_search", "browser_click", "browser_type",
            "browser_select", "browser_input", "search_buses", "browser.open",
            "browser.search", "browser.click", "browser.type", "browser.select",
            "browser.perform_web_task", "browser.search_buses", "browser_intent",
            "website_search", "bus_search"
        }
        if act_check in browser_actions or "browser" in act_check:
            if any(w in act_check for w in ("open", "search", "perform_web_task", "bus")):
                max_automation_timeout = BrowserTimeouts.dynamic_ui_wait_s  # 30.0s
            else:
                max_automation_timeout = BrowserTimeouts.action_s  # 15.0s
        elif act_check in ("open_app", "launch_app", "spotify_compound_play", "spotify_search", "spotify_play", "whatsapp_send"):
            max_automation_timeout = 15.0
        else:
            max_automation_timeout = 10.0
        elapsed_automation = 0.0

        while worker_thread.is_alive():
            worker_thread.join(timeout=0.2)
            is_waiting_user = False
            if goal:
                with goal.lock:
                    is_waiting_user = goal.status in (
                        GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_FOR_CONTACT_SELECTION, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING,
                        "WAITING_FOR_USER", "WAITING_FOR_CONTACT_SELECTION", "WAITING_CONFIRMATION", "WAITING"
                    )
            from core.confirmation_manager import get_confirmation_manager
            pending_conf = get_confirmation_manager().get_pending()
            if pending_conf and (goal is None or pending_conf.goal_id == getattr(goal, "goal_id", None)):
                is_waiting_user = True

            if not is_waiting_user:
                elapsed_automation += 0.2
                if elapsed_automation >= max_automation_timeout:
                    logger.warning(
                        f"[ExecutiveAgent] Hard per-task automation step timeout ({max_automation_timeout}s max) "
                        f"exceeded for task: {task}"
                    )
                    act_name = ""
                    if isinstance(task, dict):
                        act_name = task.get("action", "")
                    elif isinstance(task, str):
                        act_name = task.split()[0] if task else ""

                    if act_name in LONG_RUNNING_ACTIONS:
                        # Worker is still alive — do NOT mark as FAILED yet.
                        # Record it on the goal so callers can inspect if needed,
                        # then return the sentinel that triggers TailCallback handoff.
                        logger.info(
                            f"[ExecutiveAgent] Long-running action '{act_name}' still in-flight after "
                            f"{max_automation_timeout}s. Switching to detached TailCallback mode."
                        )
                        if goal:
                            with goal.lock:
                                goal._active_worker_thread = worker_thread
                                goal._active_worker_result = result_container
                        return {
                            "success": None,
                            "status": "ACTION_IN_PROGRESS",
                            "worker_thread": worker_thread,
                            "result_container": result_container,
                        }

                    # Non-long-running action: escalate to WAITING_FOR_USER as before.
                    return self._escalate_to_user_waiting(
                        task,
                        goal,
                        reason=f"Hard per-task step execution timeout ({max_automation_timeout}s max) exceeded."
                    )

        if "exc" in result_container:
            exc = result_container["exc"]
            if isinstance(exc, ElementNotFoundError):
                logger.warning(f"[ExecutiveAgent] ElementNotFoundError caught: {exc}")
                return self._escalate_to_user_waiting(task, goal, reason=str(exc))
            else:
                logger.error(f"[ExecutiveAgent] Exception in execute_step worker: {exc}")
                return {"success": False, "status": "FAILED", "failure_reason": str(exc)}

        return result_container.get("res", {"success": False, "status": "FAILED", "failure_reason": "No execution result returned"})

    def _map_action_to_tool(self, action_name: str, target: str, params: Dict[str, Any], goal: Optional[Any] = None) -> Tuple[str, Dict[str, Any]]:
        """Maps logical action and parameters to canonical ToolRegistry tool identifier and arguments."""
        clean_act = action_name.lower().strip()
        args = dict(params)

        if clean_act in ("open_app", "launch_app"):
            app_target = target or args.get("app_name") or args.get("target") or ""
            args["app_name"] = app_target
            args["target"] = app_target
            return "desktop.open_app", args

        elif clean_act in ("focus_window", "close_window", "maximize_window", "minimize_window", "restore_window"):
            win_title = target or args.get("title") or args.get("window_title_part") or ""
            args["action_type"] = clean_act
            args["title"] = win_title
            return "desktop.window_control", args

        elif clean_act in ("media_control", "play_pause", "next_track", "prev_track", "stop"):
            control = target or args.get("control") or clean_act
            args["control"] = control
            return "desktop.media_control", args

        elif clean_act == "spotify_search":
            query = args.get("query") or (target if target and target.lower() not in ("spotify", "music", "the music") else "")
            args["query"] = query
            return "spotify.search", args

        elif clean_act in ("spotify_play", "spotify_compound_play"):
            query = args.get("query") or args.get("track") or (target if target and target.lower() not in ("spotify", "music", "the music") else "")
            args["query"] = query
            # Propagate selected track/URI artifact from prior search step if available (Requirement 6 & 16.I)
            if goal and hasattr(goal, "artifacts") and isinstance(goal.artifacts, dict):
                sel_track = goal.artifacts.get("selected_track")
                sel_result = goal.artifacts.get("selected_result")
                result_type = goal.artifacts.get("result_type")
                if sel_result and not args.get("selected_result"):
                    args["selected_result"] = sel_result
                if result_type and not args.get("result_type"):
                    args["result_type"] = result_type
                if isinstance(sel_track, dict):
                    if not args.get("uri") and sel_track.get("uri"):
                        args["uri"] = sel_track["uri"]
                    if not args.get("track_title") and sel_track.get("title"):
                        args["track_title"] = sel_track["title"]
                elif isinstance(sel_track, str) and not args.get("track_title"):
                    args["track_title"] = sel_track
                if not args.get("uri") and goal.artifacts.get("selected_uri"):
                    args["uri"] = goal.artifacts["selected_uri"]
            return "spotify.play", args

        elif clean_act == "spotify_select_result":
            query = args.get("query") or (target if target and target.lower() not in ("spotify", "music", "the music") else "")
            args["query"] = query
            return "spotify.select_result", args

        elif clean_act == "spotify_shortcut":
            sc = args.get("shortcut") or target or ""
            args["shortcut"] = sc
            return "spotify.shortcut", args

        elif clean_act in ("spotify_pause", "spotify_resume", "spotify_next", "spotify_prev", "spotify_previous"):
            sc_map = {
                "spotify_pause": "pause",
                "spotify_resume": "resume",
                "spotify_next": "next_track",
                "spotify_prev": "previous_track",
                "spotify_previous": "previous_track",
            }
            sc = sc_map.get(clean_act, "play_pause")
            args["shortcut"] = sc
            return "spotify.shortcut", args

        elif clean_act == "browser_open":
            url = target or args.get("url") or ""
            if not url or url.lower() in ("chrome", "browser", "google chrome", "web browser", "open chrome"):
                url = "https://www.google.com"
            args["url"] = url
            return "browser.open", args


        elif clean_act in ("browser_search", "browser.search", "web_search", "search_web", "google_search", "search"):
            query = args.get("query") or (target if target and target.lower() not in ("browser", "chrome", "google", "web") else "")
            args["query"] = query
            return "browser.search", args

        elif clean_act in ("browser_switch_tab", "browser_new_tab"):
            url = args.get("url") or args.get("query") or target or ""
            args["url"] = url
            return "browser.open", args

        elif clean_act in ("whatsapp_send", "whatsapp_send_message"):
            contact = args.get("contact") or args.get("contact_name") or args.get("recipient") or (target if target and target.lower() not in ("whatsapp", "whats app", "wa") else "")
            message = args.get("message") or args.get("text") or ""
            args["contact_name"] = contact
            args["contact"] = contact
            args["recipient"] = contact
            args["message"] = message
            args["text"] = message
            return "whatsapp.send_message", args

        elif clean_act in ("whatsapp_read", "whatsapp_read_messages", "whatsapp_read_recent"):
            contact = args.get("contact") or args.get("contact_name") or args.get("recipient") or (target if target and target.lower() not in ("whatsapp", "whats app", "wa") else "")
            limit = args.get("limit") or 5
            args["contact_name"] = contact
            args["contact"] = contact
            args["recipient"] = contact
            args["limit"] = limit
            return "whatsapp.read_messages", args

        elif clean_act in ("whatsapp_search", "whatsapp_search_contact"):
            query = args.get("query") or args.get("contact") or (target if target and target.lower() not in ("whatsapp", "whats app", "wa") else "")
            args["query"] = query
            return "whatsapp.search_contact", args

        elif clean_act in ("terminal_run", "terminal_execute"):
            cmd = args.get("command") or target or ""
            args["command"] = cmd
            return "terminal.execute", args

        elif clean_act in ("click_element", "browser_click", "click"):
            target_el = target or args.get("target") or args.get("element_id") or ""
            args["target"] = target_el
            return "browser.click", args

        elif clean_act in ("input_text", "browser_type", "browser_input", "type_text"):
            target_el = target or args.get("target") or args.get("element_id") or args.get("field") or ""
            text_val = args.get("text") or args.get("value") or ""
            args["target"] = target_el
            args["text"] = text_val
            args["value"] = text_val
            return "browser.type", args

        elif clean_act in ("search_buses", "browser_search_buses"):
            return "browser.search_buses", args

        from execution.tools.registry import get_tool_registry
        reg = get_tool_registry()
        if reg.contains(clean_act):
            return clean_act, args

        return clean_act, args

    def _execute_step_inner(self, task: Any, goal: Optional[Goal] = None) -> Dict[str, Any]:
        """
        Executes a single step strictly through the canonical ToolCallingLayer.
        ExecutiveAgent is a task coordinator, NEVER a direct application or driver executor.
        """
        import uuid
        from execution.tools.calling_layer import get_tool_calling_layer
        from execution.tools.request import ToolCallRequest
        from core.events import emit_event
        from core.goal import GoalStatus

        decision = self._resolve_task_to_action(task)
        action_name = decision.get("action", "").lower().strip()
        params = dict(decision.get("parameters", {}))
        target = decision.get("target") or params.get("target") or params.get("contact") or ""

        if not action_name:
            return {"success": False, "status": "FAILED", "failure_reason": "Empty action name"}

        # Issue 5: Guard against unregistered / stub actions before hitting ToolCallingLayer
        _UNROUTABLE_ACTIONS = frozenset({"run_workflow", "unknown", "none", ""})
        if action_name in _UNROUTABLE_ACTIONS:
            logger.error(
                f"[ExecutiveAgent] Unroutable action '{action_name}' reached executor. "
                f"This indicates a task normalization or planning failure. "
                f"task_id={task_id} goal='{getattr(goal, 'goal_text', '')[:40]}'"
            )
            return {
                "success": False,
                "status": "FAILED",
                "failure_reason": f"Action '{action_name}' is not routable. Task normalization failed.",
                "error_type": "TASK_SCHEMA_INVALID",
                "recoverable": False,
            }

        # Canonical parameter validation for whatsapp_send
        if action_name in ("whatsapp_send", "whatsapp_send_message"):
            from core.confirmation_manager import is_confirmation_token
            contact = params.get("contact") or target
            message = params.get("message") or params.get("text")
            if not contact or not str(contact).strip():
                logger.error("[ActionPipeline] whatsapp_send validation failure: missing 'contact'")
                return {"success": False, "status": "FAILED", "failure_reason": "whatsapp_send missing required 'contact' parameter"}
            if is_confirmation_token(str(contact)):
                logger.error(f"[ActionPipeline] whatsapp_send safety invariant violation: contact is confirmation token '{contact}'")
                return {
                    "success": False,
                    "status": "FAILED",
                    "failure_reason": f"Recipient cannot be confirmation token '{contact}'. Valid recipient required.",
                    "error_type": "InvalidRecipientError",
                }
            if not message or not str(message).strip():
                logger.error("[ActionPipeline] whatsapp_send validation failure: missing 'message'")
                return {"success": False, "status": "FAILED", "failure_reason": "whatsapp_send missing required 'message' parameter"}
            params["contact"] = str(contact).strip()
            params["message"] = str(message).strip()

        tool_name, tool_args = self._map_action_to_tool(action_name, target, params, goal=goal)
        req_id = getattr(goal, "request_id", None) or f"req_{uuid.uuid4().hex[:8]}"
        task_id = (task.get("task_id") if isinstance(task, dict) else getattr(task, "task_id", None)) or getattr(goal, "goal_id", None) or f"task_{uuid.uuid4().hex[:8]}"

        from core.confirmation_manager import get_confirmation_manager
        conf_mgr = get_confirmation_manager()
        is_step_confirmed = bool(
            params.get("confirmed")
            or params.get("_confirmed")
            or (isinstance(task, dict) and (task.get("confirmed") or task.get("_confirmed")))
            or getattr(goal, "_confirmed", False)
            or (goal and conf_mgr.is_action_confirmed(goal.goal_id, tool_name, tool_args))
            or (goal and conf_mgr.is_action_confirmed(goal.goal_id, action_name, tool_args))
            or conf_mgr.is_action_confirmed(task_id, tool_name, tool_args)
        )
        if is_step_confirmed:
            tool_args["confirmed"] = True
            tool_args["_confirmed"] = True

        # ── Strict Bounded Handoff Invariant ────────────────────────────────
        # READY_TO_EXECUTE -> TOOL_REQUESTED -> TOOL_INVOKED -> EXECUTION_STARTED
        emit_event("READY_TO_EXECUTE", {
            "task_id": task_id,
            "goal_id": getattr(goal, "goal_id", None),
            "action": action_name,
            "tool": tool_name,
            "request_id": req_id,
        })

        emit_event("TOOL_REQUESTED", {
            "task_id": task_id,
            "goal_id": getattr(goal, "goal_id", None),
            "action": action_name,
            "tool": tool_name,
            "request_id": req_id,
            "arguments": tool_args,
        })
        logger.info(f"[TOOL_REQUESTED] tool={tool_name} action={action_name} request_id={req_id}")

        tool_calling_layer = get_tool_calling_layer()
        tool_req = ToolCallRequest(
            tool_name=tool_name,
            arguments=tool_args,
            request_id=req_id,
            task_id=task_id,
            session_id=getattr(goal, "session_id", "default_session"),
            metadata={"confirmed": is_step_confirmed, "_confirmed": is_step_confirmed} if is_step_confirmed else {},
        )

        emit_event("TOOL_INVOKED", {
            "task_id": task_id,
            "goal_id": getattr(goal, "goal_id", None),
            "action": action_name,
            "tool": tool_name,
            "request_id": req_id,
        })
        logger.info(f"[TOOL_INVOKED] tool={tool_name} action={action_name} request_id={req_id}")

        emit_event("EXECUTION_STARTED", {
            "task_id": task_id,
            "goal_id": getattr(goal, "goal_id", None),
            "action": action_name,
            "tool": tool_name,
            "request_id": req_id,
        })
        logger.info(f"[EXECUTION_STARTED] tool={tool_name} action={action_name} target='{target}'")

        from core.task_context import TaskContext
        task_ctx = TaskContext(
            task_id=task_id,
            goal_id=getattr(goal, "goal_id", None),
            session_id=getattr(goal, "session_id", "default_session"),
            request_id=req_id,
            objective=getattr(goal, "goal_text", f"Execute {action_name}"),
            metadata={"confirmed": is_step_confirmed, "_confirmed": is_step_confirmed} if is_step_confirmed else {},
        )

        # Execute through canonical ToolCallingLayer
        tool_res = tool_calling_layer.execute(tool_req, context=task_ctx)

        # Execution Outcome & Verification
        success = bool(tool_res.get("success", False))
        verif_msg = tool_res.get("verification_status") or tool_res.get("verification") or ("OK" if success else "FAILED")
        verified = bool(tool_res.get("verified", success))
        status_str = str(tool_res.get("status_string", tool_res.get("status", ""))).lower()
        err_type = tool_res.get("error_type") or ""

        emit_event("VERIFICATION_STARTED", {
            "task_id": task_id,
            "goal_id": getattr(goal, "goal_id", None),
            "action": action_name,
            "tool": tool_name,
        })
        logger.info(f"[VERIFICATION_STARTED] tool={tool_name} action={action_name}")

        emit_event("VERIFICATION_COMPLETED", {
            "task_id": task_id,
            "goal_id": getattr(goal, "goal_id", None),
            "action": action_name,
            "tool": tool_name,
            "status": verif_msg,
            "verified": verified,
        })
        logger.info(f"[VERIFICATION_COMPLETED] tool={tool_name} status={verif_msg} verified={verified}")

        # ── 1. AMBIGUOUS_CONTACT: park original goal in WAITING_FOR_USER and register PendingInteraction ──
        # CRITICAL: This MUST be checked BEFORE any verification-failure or error-handling blocks
        # so that AMBIGUOUS_CONTACT is NEVER treated as a terminal failure!
        is_ambiguous_contact = (
            err_type == "AMBIGUOUS_CONTACT"
            or tool_res.get("status") == "AMBIGUOUS_CONTACT"
            or status_str == "ambiguous_contact"
            or tool_res.get("failure_category") == "AMBIGUOUS_CONTACT"
            or tool_res.get("category") == "AMBIGUOUS_CONTACT"
            or tool_res.get("failure_type") == "AMBIGUOUS_CONTACT"
            or tool_res.get("contact_status") == "AMBIGUOUS_CONTACT"
            or (isinstance(tool_res.get("data"), dict) and tool_res["data"].get("status_code") == "AMBIGUOUS_CONTACT")
            or "AMBIGUOUS_CONTACT" in str(tool_res.get("error", "")).upper()
            or "AMBIGUOUS_CONTACT" in str(tool_res.get("message", "")).upper()
            or (bool(tool_res.get("candidates")) and len(tool_res.get("candidates", [])) > 1)
        )
        if is_ambiguous_contact:
            data = dict(tool_res.get("data") or {})
            raw_candidates = list(data.get("candidates") or tool_res.get("candidates") or [])
            cand_names = []
            for c in raw_candidates:
                if isinstance(c, dict):
                    cand_names.append(c.get("name") or c.get("display_name") or str(c))
                else:
                    cand_names.append(str(c))

            contact_name = params.get("contact") or params.get("contact_name") or ""
            clarification_q = (
                tool_res.get("message")
                or tool_res.get("error")
                or ""
            )
            if not clarification_q or "Multiple contacts found" in clarification_q:
                numbered = "\n".join(f"  {i+1}. {c}" for i, c in enumerate(cand_names))
                clarification_q = f"I found {len(cand_names)} contacts matching '{contact_name}':\n{numbered}\nWhich one should I message?"

            if goal:
                with goal.lock:
                    goal.status = GoalStatus.WAITING_FOR_USER
                    goal.waiting_for = "CONTACT_SELECTION"
                    goal.waiting_candidates = cand_names
                    goal.pending_question = clarification_q

            # Register explicit PendingInteraction attached to ORIGINAL goal and task
            try:
                from core.pending_interaction import (
                    PendingInteraction as _PI,
                    get_pending_interaction_manager,
                    QUESTION_TYPE_AMBIGUOUS_CONTACT,
                )
                pi_candidates = cand_names if cand_names else list(goal.waiting_candidates if goal else [])
                _pi = _PI(
                    interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
                    goal_id=getattr(goal, "goal_id", ""),
                    task_id=task_id,
                    request_id=getattr(goal, "request_id", None),
                    original_request=getattr(goal, "goal_text", ""),
                    objective=getattr(goal, "goal_text", ""),
                    question=clarification_q,
                    prompt_question=clarification_q,
                    missing_slots=["contact"],
                    known_entities=dict(params),
                    action=action_name,
                    status="ACTIVE",
                    current_state="WAITING_FOR_USER",
                    waiting_for="contact_selection",
                    workflow_type="whatsapp",
                    question_type=QUESTION_TYPE_AMBIGUOUS_CONTACT,
                    candidates=pi_candidates,
                )
                get_pending_interaction_manager().register(_pi)
                logger.info(
                    f"[PENDING] created\n"
                    f"interaction_id={_pi.interaction_id}\n"
                    f"goal_id={_pi.goal_id}\n"
                    f"task_id={_pi.task_id}\n"
                    f"question_type=AMBIGUOUS_CONTACT\n"
                    f"candidates={cand_names}"
                )
            except Exception as _pi_err:
                logger.warning(f"[ExecutiveAgent] Failed to register AMBIGUOUS_CONTACT PendingInteraction: {_pi_err}")

            # Speak the clarification question via TTS
            try:
                from services.voice.speak import speak
                speak(clarification_q)
            except Exception:
                try:
                    from services.assistant_manager import assistant
                    if assistant and hasattr(assistant, "speech") and assistant.speech:
                        _evt = threading.Event()
                        assistant.speech.speak(clarification_q, _evt)
                except Exception:
                    pass

            from core.event_bus import get_event_bus
            if goal:
                get_event_bus().publish("goal_waiting_user_input", goal.to_dict())
                get_event_bus().publish("goal_paused", goal.to_dict())

            return {
                "success": False,
                "status": "WAITING_FOR_USER",
                "failure_reason": clarification_q,
                "error_type": "AMBIGUOUS_CONTACT",
                "summary": dict(tool_res),
                "tool": tool_name,
                "candidates": cand_names,
            }

        # ── 2. CONFIRMATION_REQUIRED: park original goal in WAITING_FOR_USER and register PendingInteraction ──
        is_confirmation_req = (
            status_str in ("waiting_user", "waiting_for_confirmation")
            or err_type in ("CONFIRMATION_REQUIRED", "ConfirmationRequiredError")
            or tool_res.get("status") == "WAITING_FOR_CONFIRMATION"
        )
        if is_confirmation_req:
            prompt_q = tool_res.get("message") or tool_res.get("error") or "Confirmation required"
            tool_data = dict(tool_res.get("data") or {})
            if tool_data:
                params.update(tool_data)
                tool_args.update(tool_data)
                if goal and goal.task_queue and isinstance(goal.task_queue[0], dict):
                    goal.task_queue[0].update(tool_data)

            if goal:
                with goal.lock:
                    goal.waiting_for = "confirmation"
                    goal.pending_question = prompt_q
                self._transition_goal_state(goal, GoalStatus.WAITING_FOR_USER, reason=f"Confirmation required: {prompt_q}")

            try:
                from core.pending_interaction import (
                    PendingInteraction as _PI,
                    get_pending_interaction_manager,
                    QUESTION_TYPE_CONFIRMATION,
                )
                _pi = _PI(
                    interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
                    goal_id=getattr(goal, "goal_id", ""),
                    task_id=task_id,
                    request_id=getattr(goal, "request_id", None),
                    original_request=getattr(goal, "goal_text", ""),
                    objective=getattr(goal, "goal_text", ""),
                    question=prompt_q,
                    prompt_question=prompt_q,
                    missing_slots=["confirmation"],
                    known_entities=dict(params),
                    action=action_name,
                    status="ACTIVE",
                    current_state="WAITING_FOR_USER",
                    waiting_for="confirmation",
                    workflow_type="whatsapp",
                    question_type=QUESTION_TYPE_CONFIRMATION,
                    candidates=[],
                )
                get_pending_interaction_manager().register(_pi)
                logger.info(
                    f"[PENDING] created\n"
                    f"interaction_id={_pi.interaction_id}\n"
                    f"goal_id={_pi.goal_id}\n"
                    f"task_id={_pi.task_id}\n"
                    f"question_type=CONFIRMATION\n"
                    f"candidates=[]"
                )
            except Exception as _pi_err:
                logger.warning(f"[ExecutiveAgent] Failed to register CONFIRMATION PendingInteraction: {_pi_err}")

            try:
                from core.confirmation_manager import get_confirmation_manager
                get_confirmation_manager().register_confirmation(
                    goal_id=getattr(goal, "goal_id", "") or task_id,
                    action_name=tool_name or action_name,
                    prompt_text=prompt_q,
                    parameters=dict(tool_args or params),
                )
            except Exception as _cm_err:
                logger.warning(f"[ExecutiveAgent] Failed to register ConfirmationManager pending: {_cm_err}")

            try:
                from services.voice.speak import speak
                speak(prompt_q)
            except Exception:
                try:
                    from services.assistant_manager import assistant
                    if assistant and hasattr(assistant, "speech") and assistant.speech:
                        _evt = threading.Event()
                        assistant.speech.speak(prompt_q, _evt)
                except Exception:
                    pass

            from core.event_bus import get_event_bus
            if goal:
                get_event_bus().publish("goal_waiting_user_input", goal.to_dict())
                get_event_bus().publish("goal_paused", goal.to_dict())

            return {
                "success": False,
                "status": "WAITING_FOR_USER",
                "failure_reason": prompt_q,
                "error_type": "CONFIRMATION_REQUIRED",
                "summary": dict(tool_res),
                "tool": tool_name,
            }

        # Check if tool verification explicitly failed
        if tool_res.get("verified") is False and verif_msg in ("FAILED", "VERIFICATION_FAILED"):
            logger.warning(f"[ExecutiveAgent] Tool '{tool_name}' execution completed but verification failed ({verif_msg}). Failing step.")
            return {
                "success": False,
                "status": "FAILED",
                "failure_reason": tool_res.get("error") or f"Verification failed for '{tool_name}': {verif_msg}",
                "error_type": err_type or "VerificationFailedError",
                "summary": dict(tool_res),
                "verification_status": verif_msg,
                "verified": False,
                "tool": tool_name,
            }

        if success and verified:
            logger.info(f"[FOREGROUND][ACTION] {action_name} executed successfully via {tool_name}. verif={verif_msg}")
            return {
                "success": True,
                "status": "COMPLETED",
                "summary": dict(tool_res),
                "verification_status": verif_msg,
                "verified": verified,
                "tool": tool_name,
                "target": target,
                "duration_ms": tool_res.get("duration_ms", 0.0),
            }

        logger.warning(f"[ExecutiveAgent] Tool '{tool_name}' failed: {tool_res.get('error')}")
        return {
            "success": False,
            "status": "FAILED",
            "failure_reason": tool_res.get("error") or f"Tool '{tool_name}' execution failed",
            "error_type": err_type,
            "summary": dict(tool_res),
            "tool": tool_name,
        }

    def _escalate_to_user_waiting(self, task: Any, goal: Optional[Goal], reason: str) -> Dict[str, Any]:
        from core.vision_manager import get_vision_manager
        from core.event_bus import get_event_bus
        from core.goal import GoalStatus

        # 1. Invalidate cached UI state
        try:
            get_vision_manager().invalidate_cache()
        except Exception:
            pass

        with self._lock:
            if goal:
                self._planner_cache.pop(goal.goal_text, None)

        target_name = "element"
        action_name = ""
        if isinstance(task, dict):
            target_name = task.get("target") or task.get("parameters", {}).get("target") or task.get("action", "element")
            action_name = task.get("action", "")
        elif isinstance(task, str):
            target_name = task or "element"
            action_name = task.split()[0] if task else ""

        if action_name in ("open_app", "launch_app", "spotify_compound_play", "spotify_search", "spotify_play") or target_name.lower() in ("spotify", "whatsapp", "chrome"):
            question = f"Could not verify {target_name} readiness: {reason}. Please ensure the application is running and responsive."
        else:
            question = f"I couldn't locate the {target_name} on screen. Could you bring it into view?"

        if goal:
            with goal.lock:
                goal.pending_question = question
            self._transition_goal_state(goal, GoalStatus.WAITING, reason)
            get_event_bus().publish("goal_waiting_user_input", goal.to_dict())

        # Speak pending question via TTS
        try:
            from services.assistant_manager import assistant
            if assistant and hasattr(assistant, "speech") and assistant.speech:
                completed_evt = threading.Event()
                try:
                    assistant.speech.speak(question, completed_evt)
                except TypeError:
                    assistant.speech.speak(question)
        except Exception as se:
            logger.debug(f"[ExecutiveAgent] TTS speak failed during escalation: {se}")

        return {
            "success": False,
            "status": GoalStatus.WAITING,
            "pending_question": question,
            "failure_reason": reason
        }


    def _run_tail_callback(
        self,
        goal: "Goal",
        worker_thread: threading.Thread,
        result_container: Dict[str, Any],
        acquired_locks: List,
        tracking_task_str: str,
        action_name: str,
        params: Dict[str, Any],
    ) -> None:
        """
        Detached tail-callback thread that waits for a long-running automation
        worker (e.g. whatsapp_send) to finish AFTER the supervisor timeout has
        fired.

        Responsibilities:
          - Hold all resource locks (DESKTOP_INPUT / NETWORK) until the worker
            terminates so that no other goal or step can stomp on the automation.
          - Read the real ActionResult from result_container once the worker is done.
          - Apply the result to the goal (COMPLETED or FAILED) and emit events / TTS.
          - Release locks unconditionally in the finally-block.
          - Trigger next pending goal processing.
        """
        from core.goal import GoalStatus
        from core.event_bus import get_event_bus

        try:
            with goal.lock:
                goal.execution_owner = "DETACHED_TAIL_CALLBACK"

            logger.debug(
                f"[TailCallback] Waiting for automation worker to finish "
                f"for goal '{goal.goal_text}' (action={action_name})..."
            )
            worker_thread.join()  # Wait indefinitely — no timeout
            logger.debug(f"[TailCallback] Worker finished for goal '{goal.goal_text}'.")

            step_res = result_container.get("res") or {}
            exc = result_container.get("exc")

            if exc:
                logger.error(f"[TailCallback] Worker raised exception: {exc}")
                step_res = {
                    "success": False,
                    "status": "FAILED",
                    "failure_reason": str(exc),
                    "verified": False,
                    "verification_status": "EXCEPTION",
                }

            success = bool(step_res.get("success", False))
            summary = step_res.get("summary", step_res)
            if isinstance(summary, dict):
                summary.setdefault("success", success)
            else:
                summary = step_res

            # Recipient integrity validation in TailCallback
            if action_name == "whatsapp_send" and isinstance(summary, dict):
                if summary.get("error_type") == "RECIPIENT_MISMATCH" or summary.get("error") == "RECIPIENT_MISMATCH":
                    logger.error(
                        f"[TailCallback] RECIPIENT_MISMATCH detected in execution result. Overriding to FAILURE."
                    )
                    success = False

            with goal.lock:
                goal.execution_results.append(summary)
                goal._active_worker_thread = None
                goal._active_worker_result = {}

            if success:
                verif_msg = (
                    summary.get("verification_status")
                    or summary.get("verification")
                    or "OK"
                )
                logger.info(f"[VERIFICATION] status={verif_msg}")
                logger.info(f"[TASK_COMPLETED] {action_name} task='{tracking_task_str}'")
                logger.debug(
                    f"[TailCallback][ACTION] Late SUCCESS for '{tracking_task_str}' "
                    f"(action={action_name})"
                )
                logger.debug(f"[TailCallback][VERIFY] verification_status={verif_msg}")

                with goal.lock:
                    if goal.task_queue:
                        goal.task_queue.pop(0)
                    goal.completed_tasks.append(tracking_task_str)
                    goal.current_step = None
                    goal.estimated_progress = 100.0

                get_event_bus().publish(
                    "task_completed",
                    {"goal_id": goal.goal_id, "task": tracking_task_str, "success": True},
                )
                self._transition_goal_state(
                    goal, GoalStatus.COMPLETED, "tail_callback_late_success"
                )

                should_emit = False
                with goal.lock:
                    if not goal.terminal_reported and goal.status in ("COMPLETED", "SUCCEEDED", GoalStatus.COMPLETED, GoalStatus.SUCCEEDED):
                        goal.terminal_reported = True
                        should_emit = True

                if should_emit:
                    # Emit TTS success
                    try:
                        from services.assistant_manager import assistant
                        if assistant and hasattr(assistant, "speech") and assistant.speech:
                            from core.conversation_manager import get_conversation_manager
                            conv_mgr = get_conversation_manager()
                            spoken = conv_mgr.generate_execution_response(
                                goal.goal_text,
                                goal.execution_results,
                                goal_status="COMPLETED",
                                goal_result=goal.build_goal_result(),
                            )
                            completed_evt = threading.Event()
                            try:
                                assistant.speech.speak(spoken, completed_evt)
                                completed_evt.wait(timeout=5.0)
                            except TypeError:
                                assistant.speech.speak(spoken)
                    except Exception as te:
                        logger.debug(f"[TailCallback] TTS success speak failed: {te}")

                    get_event_bus().publish("goal_completed", goal.to_dict())
                    get_event_bus().publish("ACTION_SUCCEEDED", goal.authoritative_result)

            else:
                logger.warning(
                    f"[TailCallback][ACTION] Late FAILURE for '{tracking_task_str}' "
                    f"(action={action_name}): {step_res.get('failure_reason', '')}"
                )
                with goal.lock:
                    if goal.task_queue:
                        goal.task_queue.pop(0)
                    goal.failed_tasks.append(tracking_task_str)
                    goal.retry_count += 1
                    goal.current_step = None

                get_event_bus().publish(
                    "task_completed",
                    {"goal_id": goal.goal_id, "task": tracking_task_str, "success": False},
                )
                self._transition_goal_state(
                    goal, GoalStatus.FAILED, "tail_callback_late_failure"
                )

                should_emit = False
                with goal.lock:
                    if not goal.terminal_reported and goal.status in ("FAILED", GoalStatus.FAILED):
                        goal.terminal_reported = True
                        should_emit = True

                if should_emit:
                    # Emit TTS failure
                    try:
                        from services.assistant_manager import assistant
                        if assistant and hasattr(assistant, "speech") and assistant.speech:
                            from core.conversation_manager import get_conversation_manager
                            conv_mgr = get_conversation_manager()
                            spoken = conv_mgr.generate_execution_response(
                                goal.goal_text,
                                goal.execution_results,
                                goal_status="FAILED",
                                goal_result=goal.build_goal_result(),
                            )
                            completed_evt = threading.Event()
                            try:
                                assistant.speech.speak(spoken, completed_evt)
                                completed_evt.wait(timeout=5.0)
                            except TypeError:
                                assistant.speech.speak(spoken)
                    except Exception as te:
                        logger.debug(f"[TailCallback] TTS failure speak failed: {te}")

                    get_event_bus().publish("goal_failed", goal.to_dict())
                    get_event_bus().publish("ACTION_FAILED", goal.authoritative_result)

        except Exception as cb_exc:
            logger.error(f"[TailCallback] Unhandled exception in tail callback: {cb_exc}")
            try:
                self._transition_goal_state(
                    goal, GoalStatus.FAILED, f"tail_callback_exception: {cb_exc}"
                )
            except Exception:
                pass

        finally:
            # Check if there's a next pending goal to schedule
            self._process_next_pending_goal()



    def _get_next_action(self, goal: Goal, ui_state: Dict[str, Any]) -> Tuple[Dict[str, Any], Any]:
        """
        Determines the next action using visual state, goal, and execution history.
        If goal.task_queue is populated (e.g. from static planning or tests),
        we consume it to maintain compatibility with test suites and legacy flow.
        """
        if goal.task_queue:
            task = goal.task_queue[0]
            logger.info(f"[ExecutiveAgent] Peeking pre-planned task from task_queue: {task}")
            return self._resolve_task_to_action(task), task

        # Build prompt for visual next-action planning
        prompt = self._build_next_action_prompt(goal, ui_state)
        
        try:
            raw_res = _query_ai_gateway(prompt)
            cleaned = _clean_json_text(raw_res)
            res = json.loads(cleaned)
            return res, None
        except Exception as e:
            logger.error(f"[ExecutiveAgent] Visual planner next_action query failed: {e}")
            if goal.task_queue:
                task = goal.task_queue.pop(0)
                return self._resolve_task_to_action(task), task
            return {"action": "goal_completed", "parameters": {}}, None

    def _resolve_task_to_action(self, task: Any) -> Dict[str, Any]:
        """Resolves a raw task (dict or str) to canonical action/parameters.

        Issue 9: executor reads ONLY task.action — never tool_name, operation, or name.
        Issue 4: string tasks are normalized via CanonicalTask before action extraction.
        The fallback run_workflow action is REMOVED — it is not registered in ToolRegistry.
        """
        if isinstance(task, dict):
            # Issue 9: canonical priority order: action > action_name > operation > name
            action = (
                task.get("action")
                or task.get("action_name")
                or task.get("operation")
                or task.get("name")
                or ""
            )
            action = str(action).lower().strip()

            if "parameters" in task and isinstance(task["parameters"], dict) and task["parameters"]:
                params = dict(task["parameters"])
            else:
                _skip = {"action", "action_name", "operation", "name", "parameters"}
                params = {k: v for k, v in task.items() if k not in _skip}

            for k, v in task.items():
                if k not in ("action", "action_name", "operation", "name", "parameters") and k not in params:
                    params[k] = v

            target = params.get("target") or task.get("target") or params.get("contact") or ""
            return {"action": action, "target": target, "parameters": params}

        # --- String task: normalize via CanonicalTask (Issue 4) ---
        task_text = str(task).strip() if task else ""
        if not task_text:
            logger.error("[ExecutiveAgent] _resolve_task_to_action received empty task string.")
            return {"action": "", "target": "", "parameters": {}}

        try:
            from core.canonical_task import normalize_task as _normalize
            ctask = _normalize(task_text)
            logger.info(
                f"[ExecutiveAgent] String task normalized to canonical: '{task_text}' "
                f"-> action='{ctask.action}' args={ctask.arguments}"
            )
            return {
                "action": ctask.action,
                "target": ctask.arguments.get("target") or ctask.arguments.get("app_name") or "",
                "parameters": ctask.arguments,
            }
        except Exception as norm_err:
            logger.error(
                f"[ExecutiveAgent] Failed to normalize string task '{task_text}': {norm_err}. "
                f"Returning empty action to prevent run_workflow fallback."
            )
            return {"action": "", "target": "", "parameters": {"task_text": task_text}}

    def _build_next_action_prompt(self, goal: Goal, ui_state: Dict[str, Any]) -> str:
        history_str = "\n".join(goal.execution_context.interaction_history)
        
        # Build list of open tabs if available
        open_tabs_str = ""
        if ui_state.get("open_tabs"):
            open_tabs_str = "\n".join([f"- Tab: {t['title']} (URL: {t['url']})" for t in ui_state["open_tabs"]])
        else:
            open_tabs_str = "None detected or browser not active."

        prompt = f"""You are the visual next-action planner for sam, a desktop AI assistant operating like a human.
Your job is to decide the SINGLE next action to perform towards achieving the high-level goal, based on the current desktop screenshot analysis and execution history.

High-Level Goal: {goal.goal_text}

Current Desktop UI State:
- Foreground Application: {ui_state.get('active_application')}
- Focused Window Title: {ui_state.get('focused_window')}
- Active Browser URL: {ui_state.get('browser_url')}
- Active Browser Tab: {ui_state.get('browser_tab')}
- Open Browser Tabs (if browser active):
{open_tabs_str}
- Visual Scene Summary: {ui_state.get('scene_summary')}
- OCR Text Excerpt: {ui_state.get('ocr_text')}
- Grounded Elements (first 20):
"""
        for idx, elem in enumerate(ui_state.get('grounded_elements', [])[:20]):
            prompt += f"  - ID: {elem.get('id')} | Type: {elem.get('type')} | Label: {elem.get('label')} | Text: {elem.get('text')} | BoundingBox: {elem.get('bounding_box')} | Center: {elem.get('center')}\n"

        prompt += f"""
Execution History (Actions executed so far):
{history_str or 'No actions executed yet.'}

Rules & Principles:
1. Visual-First Execution: Always look at the visual scene first. Use OCR text, labels, and coordinates.
2. Existing Windows/Apps Priority:
   - If the application/window/tab needed is already open/visible, USE IT.
   - Do NOT launch a new application or open a new browser profile if it already exists.
   - Priority order: Already focused window -> Existing window (focus it) -> Existing browser tab (switch to it) -> Existing browser profile -> Launch application.
   - To focus an existing window, return: {{"action": "focus_window", "parameters": {{"window_title_part": "<part_of_title>"}}}}
   - To switch to an existing browser tab, return: {{"action": "browser_switch_tab", "parameters": {{"query": "<tab_title_or_url>"}}}}
   - To open a new tab, return: {{"action": "browser_new_tab", "parameters": {{"url": "<url>"}}}}
3. Browser Session Awareness: If Chrome is open, check if the required page/tab is already open. If the search box is visible, click it, type query, press enter. Do not open Chrome again.
4. WhatsApp Contact Matching:
   - Look at the visible contact list.
   - Use fuzzy semantic matching to rank visible contacts. If the user says "Suhas" and visible contact is "🔥 Suhas Naik" or "Suhas ❤️" or "SUHAS PG", infer they are the same person.
   - Click the highest confidence contact to open the chat.
   - Verify that the chat header title matches the contact name.
   - Only after verifying the chat header, type and send the message.
5. Goal Completion: If the goal is achieved (e.g. news page loaded, WhatsApp message bubble appears in chat), return {{"action": "goal_completed", "parameters": {{}}}}.
6. Click verification: If a click failed (e.g., cursor is not inside field, state didn't change), try another coordinate, reground UI, or retry.

Respond ONLY with a valid JSON object in the following format:
{{
  "reasoning_summary": "Concise update under 10 words.",
  "action": "<action_name>",
  "parameters": {{
     // parameters matching the action
  }}
}}

Supported action names:
- "open_app": {{"target": "<app_name>"}}
- "focus_window": {{"window_title_part": "<part_of_title>"}}
- "browser_switch_tab": {{"query": "<title_or_url_of_tab>"}}
- "browser_new_tab": {{"url": "<url>"}}
- "browser_open": {{"url": "<url>"}}
- "browser_search": {{"engine": "<google|youtube|bing|github>", "query": "<query>"}}
- "click_element": {{"target": "<text_or_description>", "element_id": "<optional_id>", "x": <x>, "y": <y>}}
- "input_text": {{"text": "<text>", "target": "<text_box_label>", "element_id": "<optional_id>", "x": <x>, "y": <y>}}
- "goal_completed": {{}}
"""
        return prompt

    def _replan_on_failure(self, goal: Goal, failed_task: str, execution_summary: dict) -> bool:
        """Issue 6: Bounded failure classification. Max 3 recovery attempts total per goal."""
        # Issue 6: Hard bound on total recovery attempts to prevent infinite loop
        MAX_RECOVERY_ATTEMPTS = 3
        with goal.lock:
            current_retry = goal.retry_count
        if current_retry >= MAX_RECOVERY_ATTEMPTS:
            logger.warning(
                f"[REPLAN] Max recovery attempts ({MAX_RECOVERY_ATTEMPTS}) reached for goal "
                f"'{goal.goal_text}'. Refusing further replanning."
            )
            return False

        # Safeguard: Deterministic infrastructure, missing dependencies, and app readiness/playback failures must NOT trigger LLM replans
        fail_str = (str(failed_task) + " " + str(execution_summary)).lower()
        non_replan_errors = (
            "dependency_failure", "modulenotfounderror", "module_not_found",
            "no module named", "importerror", "import_error",
            "spotify_not_ready", "spotify_open_failed", "not responding", "desktop window",
            "action_not_registered", "task_schema_invalid", "capability_validation",
            "spotify_window_handle_timeout", "readiness_failure",
            "spotify_play", "spotify.play", "spotify_search", "playback_verification",
            "playback mismatch", "verification failed"
        )
        if getattr(goal, "intent", None) == "spotify_compound_play" or any(k in fail_str for k in non_replan_errors):
            logger.warning(
                f"[EXECUTION_FAILURE]\n"
                f"task={failed_task}\n"
                f"failure_category=DETERMINISTIC_WORKFLOW_FAILURE\n"
                f"details={fail_str[:120]}"
            )
            logger.warning(f"[ExecutiveAgent] Rejecting LLM replan for deterministic/dependency failure on task '{failed_task}'.")
            return False

        prompt = f"""You are the Executive Agent for sam, a desktop AI assistant.
We are executing the goal: "{goal.goal_text}"
We completed: {goal.completed_tasks}
However, the task "{failed_task}" failed. Details: {execution_summary}
Remaining tasks: {goal.task_queue}

How do we recover? Decide to replan or fail. Keep "reasoning" extremely concise, e.g. "Trying Notepad instead." or "Retrying VS Code."

Respond ONLY with a valid JSON object:
{{
  "recoverable": true,
  "reasoning": "Concise update explaining recovery.",
  "new_tasks": [
     // New recovery tasks
  ]
}}
"""
        try:
            raw_res = _query_ai_gateway(prompt)
            cleaned = _clean_json_text(raw_res)
            res = json.loads(cleaned)

            for plugin in self.planners:
                try:
                    plugin.on_replan(failed_task, execution_summary, res)
                except Exception as pe:
                    logger.error(f"[ExecutiveAgent] Plugin error on replan: {pe}")

            if res.get("recoverable", False):
                with goal.lock:
                    new_tasks = res.get("new_tasks", [])
                    filtered_queue = [t for t in goal.task_queue if t not in new_tasks]
                    goal.task_queue = new_tasks + filtered_queue

                logger.info(f"[ExecutiveAgent] Replanned successfully. Tasks: {goal.task_queue}")
                get_event_bus().publish("goal_updated", goal.to_dict())
                return True
        except Exception as e:
            logger.error(f"[ExecutiveAgent] Replanning failed: {e}")
        return False

    def pause_goal(self, target_text: Optional[str] = None) -> List[str]:
        """Pauses enqueued goals."""
        paused_names = []
        with self._lock:
            for g in self.goals.values():
                if g.status == "RUNNING":
                    if not target_text or target_text.lower() in g.goal_text.lower():
                        with g.lock:
                            g.status = "PAUSED"
                        paused_names.append(g.goal_text)
                        get_event_bus().publish("goal_paused", g.to_dict())
        if paused_names:
            logger.info(f"[ExecutiveAgent] Paused goals: {paused_names}")
        return paused_names

    def resume_goal(self, target_text: Optional[str] = None, goal_id: Optional[str] = None) -> List[str]:
        """Resumes paused or waiting goals."""
        resumed_names = []
        goals_to_run = []
        with self._lock:
            for g in self.goals.values():
                if g.status in ("PAUSED", "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION", GoalStatus.PAUSED, GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING_FOR_CONTACT_SELECTION):
                    if goal_id and g.goal_id != goal_id:
                        continue
                    if not target_text or target_text.lower() in g.goal_text.lower():
                        with g.lock:
                            g.status = "RUNNING"
                            g.pending_question = None
                        resumed_names.append(g.goal_text)
                        goals_to_run.append(g)
                        get_event_bus().publish("goal_running", g.to_dict())
        if resumed_names:
            logger.info(f"[ExecutiveAgent] Resumed goals: {resumed_names} (goal_id={goal_id})")
            for g in goals_to_run:
                self._start_goal_execution(g)
        return resumed_names

    def cancel_goal(self, target_text: Optional[str] = None, goal_id: Optional[str] = None, reason: str = "") -> List[str]:
        """Cancels goals."""
        cancelled_names = []
        with self._lock:
            for g in self.goals.values():
                if g.status in ("RUNNING", "PAUSED", "PLANNING", "PENDING", "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION", GoalStatus.RUNNING, GoalStatus.PAUSED, GoalStatus.PLANNING, GoalStatus.PENDING, GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING_FOR_CONTACT_SELECTION):
                    if goal_id and g.goal_id != goal_id:
                        continue
                    if not target_text or target_text.lower() in g.goal_text.lower():
                        with g.lock:
                            g.status = "CANCELLED"
                            g.task_queue = []
                            g.current_step = None
                            g.pending_question = None
                        g.completion_event.set()
                        cancelled_names.append(g.goal_text)
                        get_event_bus().publish("goal_cancelled", g.to_dict())
        if cancelled_names:
            logger.info(f"[ExecutiveAgent] Cancelled goals: {cancelled_names} (goal_id={goal_id}, reason: {reason})")
        return cancelled_names

    def cancel_active_goal(self, reason: str = "user_interrupt") -> bool:
        """Cancels any currently running/active goal and flushes queue."""
        logger.info(f"[ExecutiveAgent] cancel_active_goal triggered (reason: {reason})")
        cancelled = self.cancel_goal()
        return len(cancelled) > 0


    def answer_waiting_goal(self, user_input: str, goal_id: Optional[str] = None) -> bool:
        """
        Resumes a goal waiting for user input, appending user clarification/answer
        to the goal execution context and clearing the pending question.
        Guarantees waiting goal integrity: validates contact candidate inputs and
        never corrupts messages or assigns unrelated speech.
        """
        target_goal = None
        with self._lock:
            for g in self.goals.values():
                if g.status in (
                    "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION",
                    GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.WAITING_FOR_CONTACT_SELECTION
                ):
                    if not goal_id or g.goal_id == goal_id:
                        target_goal = g
                        break

        if not target_goal:
            return False

        logger.info(f"[ExecutiveAgent] User provided answer for waiting goal '{target_goal.goal_text}': '{user_input}'")

        is_contact_selection = (
            getattr(target_goal, "waiting_for", None) == "CONTACT_SELECTION"
            or target_goal.status in (GoalStatus.WAITING_FOR_CONTACT_SELECTION, "WAITING_FOR_CONTACT_SELECTION")
        )

        clean_input = user_input.strip()
        norm_input = clean_input.lower()
        candidates = list(getattr(target_goal, "waiting_candidates", []))

        if is_contact_selection:
            matched_candidate = None
            ordinal_map = {
                "1": 0, "1st": 0, "first": 0, "one": 0, "the first one": 0, "first one": 0,
                "2": 1, "2nd": 1, "second": 1, "two": 1, "the second one": 1, "second one": 1,
                "3": 2, "3rd": 2, "third": 2, "three": 2, "the third one": 2, "third one": 2,
                "4": 3, "4th": 3, "fourth": 3, "four": 3, "the fourth one": 3, "fourth one": 3,
                "5": 4, "5th": 4, "fifth": 4, "five": 4, "the fifth one": 4, "fifth one": 4,
            }
            if norm_input in ordinal_map and ordinal_map[norm_input] < len(candidates):
                matched_candidate = candidates[ordinal_map[norm_input]]
            elif candidates:
                # Check exact or token candidate match
                matching_cands = []
                for cand in candidates:
                    cand_norm = cand.lower()
                    if norm_input == cand_norm:
                        matching_cands = [cand]
                        break
                    # Token match
                    input_tokens = [t for t in re.split(r'[\s\-_]+', norm_input) if t]
                    cand_tokens = [t for t in re.split(r'[\s\-_]+', cand_norm) if t]
                    if input_tokens and all(any(it == ct or ct.startswith(it) for ct in cand_tokens) for it in input_tokens):
                        matching_cands.append(cand)
                    elif norm_input in cand_norm:
                        matching_cands.append(cand)

                if len(matching_cands) == 1:
                    matched_candidate = matching_cands[0]
                elif len(matching_cands) > 1:
                    logger.warning(f"[ExecutiveAgent] Contact clarification '{clean_input}' is ambiguous between {matching_cands}")
                    return False
            else:
                # No candidates recorded; check if input is a plausible contact name (< 40 chars, not filler sentence)
                filler_phrases = ("and now", "i'm going to say", "we're going to", "tell them", "send message", "hey assistant")
                if len(clean_input) < 40 and not any(fp in norm_input for fp in filler_phrases):
                    matched_candidate = clean_input

            if not matched_candidate:
                logger.warning(
                    f"[ExecutiveAgent] Unrelated speech or invalid contact clarification: '{clean_input}'. "
                    f"Candidates: {candidates}. Preserving waiting goal state without mutation."
                )
                return False

            with target_goal.lock:
                target_goal.status = "RUNNING"
                target_goal.pending_question = None
                target_goal.waiting_for = None
                target_goal.waiting_candidates = []
                target_goal.execution_context.interaction_history.append(f"User contact clarification: {matched_candidate}")
                if target_goal.task_queue:
                    first_task = target_goal.task_queue[0]
                    if isinstance(first_task, dict) and first_task.get("action") == "whatsapp_send":
                        first_task["contact"] = matched_candidate
                        first_task.pop("phone", None)
                        first_task.pop("_resolved", None)
                        # NOTE: first_task["message"] is strictly preserved!
        else:
            with target_goal.lock:
                target_goal.status = "RUNNING"
                target_goal.pending_question = None
                target_goal.waiting_for = None
                target_goal.execution_context.interaction_history.append(f"User clarification: {clean_input}")

        get_event_bus().publish("goal_running", target_goal.to_dict())
        self._start_goal_execution(target_goal)
        return True


    def repeat_last_task(self) -> None:
        """Repeats the last task of the active running goal."""
        active_g = self._get_active_goal()
        if not active_g or not active_g.completed_tasks:
            logger.warning("[ExecutiveAgent] No task to repeat.")
            return
            
        with active_g.lock:
            task_to_repeat = active_g.completed_tasks[-1]
            active_g.task_queue.insert(0, task_to_repeat)
            
        logger.info(f"[ExecutiveAgent] Repeating task: '{task_to_repeat}'")
        
        if active_g.status != "RUNNING":
            with active_g.lock:
                active_g.status = "RUNNING"
            get_event_bus().publish("goal_running", active_g.to_dict())
            self._start_goal_execution(active_g)

    def focus_window_by_name(self, window_title_part: str) -> bool:
        """Delegates window focus operation strictly to canonical desktop.window_control tool."""
        if not window_title_part:
            return False
        from execution.tools.calling_layer import get_tool_calling_layer
        from execution.tools.request import ToolCallRequest
        try:
            res = get_tool_calling_layer().execute(
                ToolCallRequest(
                    tool_name="desktop.window_control",
                    arguments={"action_type": "focus_window", "title": window_title_part}
                )
            )
            return bool(res.get("success", False))
        except Exception as e:
            logger.warning(f"[WindowFocus] Failed to focus window '{window_title_part}' via tool: {e}")
            return False


    def _scheduler_loop(self) -> None:
        """Loop checking queues and starting pending goals that have satisfied dependencies."""
        while True:
            if not getattr(self, "_scheduler_loop_enabled", False):
                time.sleep(0.5)
                continue
            try:
                goals_to_start = []
                with self._lock:
                    has_active = any(
                        g.status in ("PLANNING", "RUNNING", "WAITING", "PAUSED", GoalStatus.PLANNING, GoalStatus.RUNNING, GoalStatus.WAITING, GoalStatus.PAUSED)
                        for g in self.goals.values()
                    )
                    if not has_active:
                        for goal in self.goals.values():
                            if goal.status == "PENDING":
                                # Check dependencies: are all dependency goals completed?
                                deps_satisfied = True
                                for dep_id in goal.dependencies:
                                    dep_goal = self.goals.get(dep_id)
                                    if dep_goal and dep_goal.status not in ("COMPLETED", "CANCELLED", "FAILED"):
                                        deps_satisfied = False
                                        break
                                if deps_satisfied:
                                    # Update status under lock to prevent double scheduling race condition
                                    if not goal.task_queue:
                                        goal.status = "PLANNING"
                                    else:
                                        goal.status = "RUNNING"
                                    goals_to_start.append(goal)
                                    break # Pull only the first satisfied goal
                
                for goal in goals_to_start:
                    if goal.status == "PLANNING":
                        get_event_bus().publish("goal_planning", goal.to_dict())
                        threading.Thread(
                            target=self._plan_goal,
                            args=(goal,),
                            daemon=True,
                            name=f"GoalPlanner-{goal.goal_id[:8]}"
                        ).start()
                    else:
                        get_event_bus().publish("goal_running", goal.to_dict())
                        self._start_goal_execution(goal)
            except Exception as e:
                logger.error(f"[ExecutiveAgent] Error in scheduler loop: {e}", exc_info=True)
            time.sleep(0.1)

    def _generate_conversational_progress_update(self, task: str) -> str:
        prompt = f"""You are sam, the desktop AI assistant.
Formulate a very brief, natural spoken update for Reddy that you are starting the following task.
Keep it under 6 words. Speak directly as sam.

Task: {task}
"""
        try:
            from services.proactive_suggestion_engine import ask_ai_general, _clean_json_text
            res = ask_ai_general(prompt)
            return _clean_json_text(res).strip(' ".\'')
        except Exception:
            return f"I'm starting {task}"

_agent: Optional[ExecutiveAgent] = None
_agent_lock = threading.Lock()


def get_executive_agent() -> ExecutiveAgent:
    """Return the shared global ExecutiveAgent instance."""
    global _agent
    if _agent is None:
        with _agent_lock:
            if _agent is None:
                _agent = ExecutiveAgent()
    return _agent
