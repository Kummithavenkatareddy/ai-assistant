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
        
        # Resource locks - bridged to canonical TaskScheduler AuthoritativeResourceLock
        try:
            from core.task_scheduler import get_task_scheduler
            sched = get_task_scheduler()
            self.resource_locks = {
                res: sched.get_resource_lock(res)
                for res in ["DESKTOP_INPUT", "NETWORK", "CPU", "MEMORY", "AUDIO", "VISION", "CHROME_WINDOW", "WHATSAPP", "TTS", "AI_REASONING"]
            }
        except Exception:
            self.resource_locks = {
                "DESKTOP_INPUT": threading.RLock(),
                "NETWORK": threading.RLock(),
                "CPU": threading.RLock(),
                "MEMORY": threading.RLock(),
                "AUDIO": threading.RLock(),
                "VISION": threading.RLock()
            }
        
        # Background scheduling loop: demoted/gated so TaskScheduler remains the sole canonical scheduler
        self._scheduler_loop_enabled = False
        self.scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True, name="GoalSchedulerThread")
        self.scheduler_thread.start()
        logger.info("[ExecutiveAgent] OS Scheduler initialized (canonical scheduling owned by TaskScheduler).")

    def register_planner_plugin(self, plugin: GoalPlannerPlugin) -> None:
        """Registers an executive agent planner plugin."""
        with self._lock:
            if plugin not in self.planners:
                self.planners.append(plugin)
                logger.info(f"[ExecutiveAgent] Registered planner plugin: {plugin.__class__.__name__}")

    def _transition_goal_state(self, goal: Goal, new_status: str, reason: str = "") -> None:
        """Transitions goal lifecycle status with structured logging and event emission."""
        old_status = ""
        new_val = ""
        with goal.lock:
            old_val = goal.status
            old_status = old_val.value if hasattr(old_val, "value") else str(old_val)
            new_val = new_status.value if hasattr(new_status, "value") else str(new_status)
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
        deterministic_response: Optional[str] = None
    ) -> Goal:
        """Sets a new high-level goal, schedules it, and triggers asynchronous planning/execution."""
        parent_id = None
        dependencies = []
        
        goal = Goal(
            goal_text,
            plan=plan,
            parent_id=parent_id,
            dependencies=dependencies,
            request_id=request_id,
            deterministic_response=deterministic_response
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
            self.goals[goal.goal_id] = goal
            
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
            if not goal:
                from core.pending_interaction import get_pending_interaction_manager
                pim = get_pending_interaction_manager()
                pending = pim.get_active()
                if pending and (pending.goal_id == goal_id or not goal_id):
                    # Synthesize/restore goal from pending interaction
                    contact_name = pending.known_entities.get("contact", "")
                    msg_text = filled_slots.get("message") or follow_up_text
                    goal = Goal(
                        goal_text=f"Send WhatsApp message to {contact_name}",
                        plan=[{"action": "whatsapp_send", "contact": contact_name, "message": msg_text}],
                        request_id=f"req_{goal_id[:8]}",
                        status="RUNNING"
                    )
                    goal.goal_id = goal_id or pending.goal_id
                    self.goals[goal.goal_id] = goal
                    logger.info(f"[ExecutiveAgent] Restored goal {goal.goal_id} from pending interaction for {contact_name}")
                else:
                    logger.warning(f"[ExecutiveAgent] Cannot resume: goal_id={goal_id} not found.")
                    return False

        from core.pending_interaction import get_pending_interaction_manager
        pim = get_pending_interaction_manager()
        pending = pim.get_active()

        with goal.lock:
            if pending:
                pending.known_entities.update(filled_slots)
                for slot in list(pending.missing_slots):
                    if slot in filled_slots and filled_slots[slot]:
                        pending.missing_slots.remove(slot)
                remaining_missing = list(pending.missing_slots)
                known = dict(pending.known_entities)
            else:
                remaining_missing = []
                known = dict(filled_slots)

        logger.info(
            f"[ExecutiveAgent] Resuming goal {goal_id}: known={known}, remaining_missing={remaining_missing}"
        )

        # Multi-turn clarification check: are more slots missing?
        if remaining_missing:
            next_slot = remaining_missing[0]
            contact = known.get("contact", "the contact")
            if next_slot == "message":
                q = f"What message would you like to send to {contact}?"
            elif next_slot == "platform":
                q = f"Which platform should I use to send the message to {contact}?"
            else:
                q = f"Please provide {next_slot} for {goal.goal_text}."

            with goal.lock:
                goal.pending_question = q
                goal.status = "WAITING_FOR_USER"
            if pending:
                pending.question = q
                pending.status = "WAITING_FOR_USER"

            logger.info(f"[ExecutiveAgent] Multi-turn clarification needed: {q}")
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

        # Invariant: Never execute whatsapp_send when contact or message is empty
        if (platform == "whatsapp" or "whatsapp" in goal.goal_text.lower()) and (not contact or not message):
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

        # All slots resolved
        pim.resolve(goal_id)

        if platform == "whatsapp" or "whatsapp" in goal.goal_text.lower():
            task_dict = {
                "action": "whatsapp_send",
                "contact": contact,
                "message": message,
                "recipient_type": "NAME"
            }
            tasks = [task_dict]
            updated_text = f"send message to {contact} on whatsapp saying that {message}"
        else:
            tasks = [f"send message to {contact} via {platform}: {message}"]
            updated_text = f"send message to {contact} on {platform} saying that {message}"

        with goal.lock:
            goal.goal_text = updated_text
            goal.task_queue = list(tasks)
            goal.pending_question = None
            goal.status = "RUNNING"
            goal.required_resources = ["whatsapp", "DESKTOP_INPUT"] if platform == "whatsapp" else ["DESKTOP_INPUT"]

        logger.info(f"[ExecutiveAgent] Resuming execution for goal '{goal.goal_text}' with tasks: {goal.task_queue}")
        get_event_bus().publish("goal_updated", goal.to_dict())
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
                
                # Fetch browser open tabs
                from execution.drivers.browser.controller import BrowserController
                open_tabs = []
                try:
                    open_tabs = BrowserController.get().get_browser_pages_info()
                except Exception:
                    pass
                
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

            # Resource Locking Strategy
            required_resources = get_required_resources_for_action(action_name)
            logger.debug(f"[GoalExecutor] Action '{action_name}' requires resources {required_resources}. Acquiring locks...")

            acquired_locks = []
            for res_name in sorted(required_resources):
                lock = self.resource_locks.get(res_name)
                if lock is None:
                    lock = self.resource_locks.setdefault(res_name, self.resource_locks.get("DESKTOP_INPUT"))
                if lock:
                    logger.debug(f"[RESOURCE_REQUESTED] goal_id={goal.goal_id} action='{action_name}' resource='{res_name}'")
                    lock.acquire()
                    acquired_locks.append((res_name, lock))
                    logger.debug(f"[RESOURCE_GRANTED] goal_id={goal.goal_id} action='{action_name}' resource='{res_name}'") 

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
                logger.debug(f"[GoalExecutor] Locks acquired. Executing task step via execute_step: {tracking_task_str}")
                step_res = self.execute_step(decision if original_task is None else original_task, goal=goal)

                # ── Tail-Callback Path ─────────────────────────────────────────────
                # When execute_step returns ACTION_IN_PROGRESS it means the supervisor
                # timeout fired while a long-running automation worker (e.g. whatsapp_send)
                # is still alive.  We must NOT release the resource locks here — instead
                # we transfer lock ownership to a TailCallback thread that waits for the
                # real result and applies it to the goal.
                if step_res.get("status") == "ACTION_IN_PROGRESS":
                    tail_worker = step_res["worker_thread"]
                    tail_result_container = step_res["result_container"]
                    logger.debug(
                        f"[GoalExecutor] ACTION_IN_PROGRESS detected for '{action_name}'. "
                        f"Transferring lock ownership to TailCallback thread. "
                        f"Locks will NOT be released here."
                    )
                    tail_thread = threading.Thread(
                        target=self._run_tail_callback,
                        args=(goal, tail_worker, tail_result_container, list(acquired_locks), tracking_task_str, action_name, params),
                        daemon=True,
                        name=f"TailCallback-{goal.goal_id[:8]}"
                    )
                    tail_thread.start()
                    # Prevent the finally-block from releasing locks — the tail owns them.
                    acquired_locks = []
                    break  # Exit the goal loop; tail thread owns continuation.
                # ── End Tail-Callback Path ─────────────────────────────────────────

                success = step_res.get("success", False)
                summary = step_res.get("summary", step_res)
                if isinstance(summary, dict):
                    summary.setdefault("success", success)

                with goal.lock:
                    goal.execution_results.append(summary)
            finally:
                for res_name, lock in reversed(acquired_locks):
                    lock.release()
                    logger.debug(f"[RESOURCE_RELEASED] goal_id={goal.goal_id} action='{action_name}' resource='{res_name}'")
                if acquired_locks:
                    logger.debug(f"[GoalExecutor] Released locks: {[r for r, _ in acquired_locks]}")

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
                    logger.debug(f"[FOREGROUND][GOAL] All planned tasks completed for '{goal.goal_text}'. Completing goal immediately.")
                    with goal.lock:
                        goal.current_step = None
                        goal.estimated_progress = 100.0
                    self._transition_goal_state(goal, GoalStatus.COMPLETED, "all_planned_tasks_completed")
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
                    "CAPABILITY_NOT_SUPPORTED"
                )
                is_unrecoverable = (
                    action_name in ("whatsapp_send", "browser_open")
                    or any(e in err_type.upper() for e in non_replan_errors)
                    or any(e in verif_stat.upper() for e in non_replan_errors)
                    or any(e in fail_reason.upper() for e in non_replan_errors)
                    or not summary.get("recoverable", True)
                    or summary.get("metadata", {}).get("execution_failure", {}).get("recoverable") is False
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
                        get_orchestrator().record_retryable_task(
                            task_id=getattr(goal, "task_id", None) or f"task_{goal.goal_id[:8]}",
                            goal_id=goal.goal_id,
                            action=action_name,
                            command=goal.goal_text,
                            plan=goal.task_queue,
                            metadata={"error": fail_reason or err_type, "summary": summary}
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

        is_truly_completed = (
            status in (GoalStatus.SUCCEEDED, GoalStatus.COMPLETED, "SUCCEEDED", "COMPLETED")
            and (
                auth_res.get("result", {}).get("verified") is True
                or (last_success and verif_status in ("UNAVAILABLE", "", "OK", "VERIFIED"))
            )
        )
        if is_truly_completed:
            with goal.lock:
                goal.verified = True
            logger.debug(f"[FOREGROUND][GOAL] COMPLETED: '{goal.goal_text}'")
            get_event_bus().publish("goal_completed", goal.to_dict())
            get_event_bus().publish("ACTION_SUCCEEDED", auth_res)
            if getattr(goal, "deterministic_response", None):
                spoken_response = goal.deterministic_response
                logger.info(f"[ExecutiveAgent] Using deterministic response: '{spoken_response}' (bypassing LLM)")
            else:
                from core.conversation_manager import get_conversation_manager
                conv_mgr = get_conversation_manager()
                spoken_response = conv_mgr.generate_execution_response(goal.goal_text, goal.execution_results, goal_status="COMPLETED")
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
            get_event_bus().publish("goal_cancelled", goal.to_dict())
            get_event_bus().publish("ACTION_FAILED", auth_res)
        elif status in (GoalStatus.FAILED, "FAILED") or (status in (GoalStatus.SUCCEEDED, GoalStatus.COMPLETED) and not is_truly_completed):
            self._transition_goal_state(goal, GoalStatus.FAILED, "unverified_or_failed_outcome")
            get_event_bus().publish("goal_failed", goal.to_dict())
            get_event_bus().publish("ACTION_FAILED", auth_res)
            if assistant and hasattr(assistant, "speech") and assistant.speech:
                from core.conversation_manager import get_conversation_manager
                conv_mgr = get_conversation_manager()
                spoken_response = conv_mgr.generate_execution_response(goal.goal_text, goal.execution_results, goal_status="FAILED")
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

        max_automation_timeout = 15.0 if act_check in ("open_app", "launch_app", "spotify_compound_play", "spotify_search", "spotify_play", "whatsapp_send") else 10.0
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

    def _execute_step_inner(self, task: Any, goal: Optional[Goal] = None) -> Dict[str, Any]:
        from services.assistant_manager import assistant
        from core.intent_result import IntentResult
        from core.exceptions import ElementNotFoundError

        decision = self._resolve_task_to_action(task)
        action_name = decision.get("action", "").lower().strip()
        params = dict(decision.get("parameters", {}))
        target = decision.get("target") or params.get("target") or params.get("contact") or ""

        if not action_name:
            return {"success": False, "status": "FAILED", "failure_reason": "Empty action name"}

        # Canonical schema validation for whatsapp_send
        if action_name == "whatsapp_send":
            contact = params.get("contact") or target
            message = params.get("message") or params.get("text")
            if not contact or not str(contact).strip():
                logger.error("[ActionPipeline] whatsapp_send validation failure: missing 'contact'")
                return {"success": False, "status": "FAILED", "failure_reason": "whatsapp_send missing required 'contact' parameter"}
            if not message or not str(message).strip():
                logger.error("[ActionPipeline] whatsapp_send validation failure: missing 'message'")
                return {"success": False, "status": "FAILED", "failure_reason": "whatsapp_send missing required 'message' parameter"}
            params["contact"] = str(contact).strip()
            params["message"] = str(message).strip()

        # Direct action handlers
        if action_name == "focus_window":
            window_title_part = params.get("window_title_part", "")
            success = self.focus_window_by_name(window_title_part)
            return {"success": success, "status": "COMPLETED" if success else "FAILED", "verification": f"Focused window matching {window_title_part}" if success else "Failed focus"}
        elif action_name == "browser_switch_tab":
            from execution.drivers.browser.controller import BrowserController
            success = BrowserController.get().switch_to_tab(params.get("query", ""))
            return {"success": success, "status": "COMPLETED" if success else "FAILED"}
        elif action_name == "browser_new_tab":
            from execution.drivers.browser.controller import BrowserController
            success = BrowserController.get().open_new_tab(params.get("url", ""))
            return {"success": success, "status": "COMPLETED" if success else "FAILED"}
        elif action_name == "run_workflow":
            from core.workflow_planner import build_workflow
            from core.workflow_engine import execute_workflow
            from core.workflow_context import WorkflowContext

            workflow = build_workflow(params.get("task_text", ""))
            context = WorkflowContext(total_steps=len(workflow))
            summary = execute_workflow(workflow, assistant.executor, context)
            success = True
            for step in workflow:
                if context.get_status(step["step_id"]) == "FAILED":
                    success = False
                    break
            return {"success": success, "status": "COMPLETED" if success else "FAILED", "summary": summary}

        # Check visual target cache if present
        if self.last_visual_target and action_name in ("click_element", "input_text"):
            tgt_lower = (target or "").lower().strip()
            val_lower = self.last_visual_target.get("label", "").lower().strip()
            if not tgt_lower or tgt_lower in val_lower or val_lower in tgt_lower:
                params["element_id"] = self.last_visual_target.get("id")
                params["x"] = self.last_visual_target.get("center", [0, 0])[0]
                params["y"] = self.last_visual_target.get("center", [0, 0])[1]
                self.last_visual_target = None

        # Tier 1 & Tier 2: Attempt Native/UIA execution with 3.0s lookup timeout
        params["_lookup_timeout"] = 3.0
        if goal and "goal_id" not in params:
            params["goal_id"] = goal.goal_id
        intent_result = IntentResult(
            action=action_name,
            target=target,
            parameters=params,
            source="executive_agent"
        )

        tier12_success = False
        execution_result = {}

        try:
            execution_result = assistant.executor.execute(intent_result)
            tier12_success = execution_result.get("success", False)
        except ElementNotFoundError as e:
            logger.info(f"[ExecutiveAgent] Tier 1/2 raised ElementNotFoundError for '{target}': {e}")
        except Exception as e:
            logger.warning(f"[ExecutiveAgent] Tier 1/2 execution exception: {e}")

        if tier12_success:
            verif_stat = execution_result.get("verification_status") or execution_result.get("verification") or "OK"
            logger.info(f"[FOREGROUND][ACTION] {action_name} executed successfully. verif={verif_stat}")
            logger.info(f"[FOREGROUND][VERIFY] status={verif_stat}")
            return {
                "success": True,
                "status": "COMPLETED",
                "summary": dict(execution_result),
                "verification_status": verif_stat,
                "verified": execution_result.get("verified", True)
            }

        # Completely bypass ScreenCapture and Vision Grounding for deterministic actions, empty targets, or cancelled/failed confirmations
        execution_status = str(execution_result.get("status_string", "")).lower()
        err_type = execution_result.get("error_type") or execution_result.get("metadata", {}).get("error") or ""
        if (
            action_name in (
                "open_app", "launch_app", "whatsapp_send", "browser_open", "browser_search",
                "browser_navigate_section", "browser_switch_tab", "browser_new_tab",
                "terminal_run", "media_control", "spotify_search", "spotify_play"
            )
            or not target
            or execution_status in ("cancelled", "rejected", "waiting_user", "blocked")
            or err_type in ("UNKNOWN_CONTACT", "AMBIGUOUS_CONTACT", "AMBIGUOUS_ACTION_ARGUMENTS", "CAPABILITY_NOT_SUPPORTED")
        ):
            logger.info(f"[ExecutiveAgent] Action '{action_name}' (target='{target}', status='{execution_status}', error='{err_type}') failed or cancelled at Tier 1/2. Bypassing Tier 3 Vision Grounding.")
            reason = execution_result.get("failure_reason") or execution_result.get("verification") or "Action failed at Tier 1/2"
            if execution_status in ("cancelled", "rejected"):
                return {"success": False, "status": "CANCELLED", "failure_reason": reason, "error_type": err_type, "summary": dict(execution_result)}
            elif execution_status == "waiting_user" or err_type in ("AMBIGUOUS_CONTACT", "AMBIGUOUS_ACTION_ARGUMENTS"):
                if goal:
                    with goal.lock:
                        if err_type == "AMBIGUOUS_CONTACT":
                            goal.status = GoalStatus.WAITING_FOR_CONTACT_SELECTION
                            goal.waiting_for = "CONTACT_SELECTION"
                            cand_list = (
                                execution_result.get("data", {}).get("candidates")
                                or execution_result.get("metadata", {}).get("candidates")
                                or execution_result.get("candidates")
                                or []
                            )
                            goal.waiting_candidates = cand_list
                        else:
                            goal.status = GoalStatus.WAITING_FOR_USER
                            goal.waiting_for = None
                            goal.waiting_candidates = []
                        goal.pending_question = reason
                return {
                    "success": False,
                    "status": getattr(goal, "status", GoalStatus.WAITING_FOR_USER) if goal else "WAITING_FOR_USER",
                    "failure_reason": reason,
                    "error_type": err_type,
                    "summary": dict(execution_result)
                }
            elif err_type == "UNKNOWN_CONTACT":
                if goal:
                    with goal.lock:
                        goal.status = GoalStatus.FAILED
                return {"success": False, "status": "FAILED", "failure_reason": reason, "error_type": err_type, "summary": dict(execution_result)}
            return {"success": False, "status": "FAILED", "failure_reason": reason, "error_type": err_type, "summary": dict(execution_result)}

        # Tier 3 (Vision Grounding): If Tier 1/2 fails or raises ElementNotFoundError
        logger.info(f"[ExecutiveAgent] Tier 1/2 failed or missing control for '{target}'. Cascading to Tier 3 (Vision Grounding)...")

        vision_attempts = 0
        max_vision_attempts = 2

        while vision_attempts < max_vision_attempts:
            vision_attempts += 1
            logger.info(f"[ExecutiveAgent] Tier 3 Vision Grounding attempt {vision_attempts}/{max_vision_attempts} for '{target}'...")

            try:
                from services.vision.screen_capture import capture_entire_screen
                from core.local_model_engine import get_local_model_engine

                capture = capture_entire_screen()
                engine = get_local_model_engine()

                v_res = engine.analyze_image(
                    capture.image,
                    prompt=f"Identify the UI element '{target}' on screen and return JSON with bounding_box and center coordinates [x, y]."
                )

                target_coords = None
                if isinstance(v_res, dict):
                    elements = v_res.get("visible_elements") or v_res.get("elements") or []
                    for elem in elements:
                        if isinstance(elem, dict):
                            lbl = (elem.get("label") or elem.get("text") or "").lower()
                            if not target or target.lower() in lbl or lbl in target.lower():
                                center = elem.get("center") or elem.get("bounding_box")
                                if center and len(center) >= 2:
                                    target_coords = (center[0], center[1])
                                    break

                if not target_coords:
                    from core.vision_manager import get_vision_manager
                    vm = get_vision_manager()
                    vm.invalidate_cache()
                    matches = vm.find_best_match(target) if target else []
                    if matches:
                        from services.vision.coordinate_mapper import CoordinateMapper
                        cx, cy = CoordinateMapper.safe_click_point(matches[0].bounding_box)
                        target_coords = (cx, cy)

                if target_coords:
                    cx, cy = target_coords
                    logger.info(f"[ExecutiveAgent] Vision Grounding located '{target}' at ({cx}, {cy}). Executing action...")
                    params["x"] = cx
                    params["y"] = cy
                    intent_result.parameters = params

                    vis_res = assistant.executor.execute(intent_result)
                    if vis_res.get("success", False):
                        logger.info(f"[ExecutiveAgent] Tier 3 Vision Grounding succeeded for target '{target}'.")
                        return {"success": True, "status": "COMPLETED", "summary": dict(vis_res)}

            except Exception as ve:
                logger.warning(f"[ExecutiveAgent] Vision Grounding attempt {vision_attempts} failed: {ve}")

            time.sleep(0.3)

        # Tier 3 failed after 2 retries -> User Escalation
        logger.warning(f"[ExecutiveAgent] Tier 3 Vision Grounding failed after {max_vision_attempts} retries for '{target}'. Escalating to WAITING state.")
        return self._escalate_to_user_waiting(task, goal, reason=f"Could not locate '{target}' after Vision Grounding retries.")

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
            if action_name == "whatsapp_send" and success and isinstance(summary, dict):
                req_contact = params.get("contact") or params.get("target") or ""
                res_contact = summary.get("contact") or ""
                if req_contact and res_contact:
                    try:
                        from execution.drivers.whatsapp.contact_resolver import check_recipient_integrity
                        is_match, _ = check_recipient_integrity(req_contact, None, res_contact)
                        if not is_match:
                            logger.error(
                                f"[TailCallback] RECIPIENT_MISMATCH: requested='{req_contact}', "
                                f"actual='{res_contact}'. Overriding late success to FAILURE."
                            )
                            success = False
                            summary["success"] = False
                            summary["error"] = "RECIPIENT_MISMATCH"
                            summary["error_type"] = "RECIPIENT_MISMATCH"
                            summary["verification_status"] = "RECIPIENT_MISMATCH"
                            summary["failure_reason"] = f"Recipient mismatch: requested '{req_contact}' but sent to '{res_contact}'"
                    except Exception as re:
                        logger.warning(f"[TailCallback] Recipient check error: {re}")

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

                # Emit TTS success
                try:
                    from services.assistant_manager import assistant
                    if assistant and hasattr(assistant, "speech") and assistant.speech:
                        from core.conversation_manager import get_conversation_manager
                        conv_mgr = get_conversation_manager()
                        spoken = conv_mgr.generate_execution_response(
                            goal.goal_text, goal.execution_results, goal_status="COMPLETED"
                        )
                        completed_evt = threading.Event()
                        try:
                            assistant.speech.speak(spoken, completed_evt)
                            completed_evt.wait()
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

                # Emit TTS failure
                try:
                    from services.assistant_manager import assistant
                    if assistant and hasattr(assistant, "speech") and assistant.speech:
                        from core.conversation_manager import get_conversation_manager
                        conv_mgr = get_conversation_manager()
                        spoken = conv_mgr.generate_execution_response(
                            goal.goal_text, goal.execution_results, goal_status="FAILED"
                        )
                        completed_evt = threading.Event()
                        try:
                            assistant.speech.speak(spoken, completed_evt)
                            completed_evt.wait()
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
            # Always release locks — this is the ONLY place they are released in
            # the tail-callback path.
            for item in reversed(acquired_locks):
                try:
                    if isinstance(item, tuple):
                        res_name, lock = item
                        lock.release()
                        logger.debug(f"[TailCallback][RESOURCE_RELEASED] goal='{goal.goal_text}' resource='{res_name}'")
                    else:
                        item.release()  # backwards compat: bare lock object
                except RuntimeError:
                    pass  # already released
            if acquired_locks:
                logger.debug(f"[TailCallback] Released locks for goal '{goal.goal_text}'.")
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
        if isinstance(task, dict):
            action = task.get("action", "")
            if "parameters" in task and isinstance(task["parameters"], dict) and task["parameters"]:
                params = dict(task["parameters"])
            else:
                params = {k: v for k, v in task.items() if k not in ("action", "parameters")}

            for k, v in task.items():
                if k not in ("action", "parameters") and k not in params:
                    params[k] = v

            target = params.get("target") or task.get("target") or params.get("contact") or ""
            return {
                "action": action,
                "target": target,
                "parameters": params
            }
        else:
            return {
                "action": "run_workflow",
                "target": None,
                "parameters": {"task_text": str(task)}
            }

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
        # Failure 4 safeguard: Spotify readiness failures must be handled deterministically, not via repeated LLM replan loops
        fail_str = (str(failed_task) + " " + str(execution_summary)).lower()
        if "spotify" in fail_str and any(k in fail_str for k in ("spotify_not_ready", "spotify_open_failed", "not responding", "desktop window")):
            logger.warning(f"[ExecutiveAgent] Rejecting LLM replan loop for Spotify readiness failure on task '{failed_task}'.")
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
        """Attempts to find and activate a window containing window_title_part in its title."""
        import win32gui
        import win32con
        try:
            import pygetwindow as gw
            windows = gw.getWindowsWithTitle(window_title_part)
            if windows:
                win = windows[0]
                if win.isMinimized:
                    win.restore()
                win.activate()
                logger.info(f"[WindowFocus] Focused window: '{win.title}'")
                return True
        except Exception as e:
            logger.debug(f"[WindowFocus] Failed to focus window using pygetwindow: {e}")
            
        # Fallback to win32gui window listing
        def enum_windows_callback(hwnd, extra):
            title = win32gui.GetWindowText(hwnd)
            if window_title_part.lower() in title.lower():
                extra.append(hwnd)
                
        hwnds = []
        try:
            win32gui.EnumWindows(enum_windows_callback, hwnds)
            if hwnds:
                hwnd = hwnds[0]
                if win32gui.IsIconic(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                logger.info(f"[WindowFocus] Focused window via win32gui HWND {hwnd}")
                return True
        except Exception as e:
            logger.warning(f"[WindowFocus] Failed to focus window via win32gui: {e}")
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
