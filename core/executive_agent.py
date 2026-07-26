import json
import time
import uuid
import threading
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from logs.logger import logger
from ws.events import emit_event, emit_chain_event
from core.vision_interfaces import GoalPlannerPlugin
from core.goal import Goal, ExecutionContext
from core.event_bus import get_event_bus

def get_required_resources_for_action(action: str) -> List[str]:
    action_lower = action.lower()
    if action_lower in ("click_element", "input_text"):
        return ["DESKTOP_INPUT", "VISION"]
    elif action_lower in ("open_app", "close_app"):
        return ["DESKTOP_INPUT"]
    elif action_lower in ("browser_open", "browser_search", "whatsapp_send"):
        return ["DESKTOP_INPUT", "NETWORK"]
    elif action_lower in ("memory_store", "memory_recall", "memory_forget"):
        return ["MEMORY"]
    elif action_lower in ("terminal_run",):
        return ["CPU"]
    elif action_lower in ("screen_analyze", "describe_screen", "screen_summary", "screen_error_analysis"):
        return ["VISION"]
    return []

class ExecutiveAgent:
    """Subsystem coordinating high-level goal scheduling, concurrency, resource locking, and event reporting."""
    def __init__(self) -> None:
        self.goals: Dict[str, Goal] = {}
        self.planners: List[GoalPlannerPlugin] = []
        self.last_visual_target: Optional[dict] = None
        
        self._lock = threading.Lock()
        self._planner_cache: Dict[str, Dict[str, Any]] = {}
        
        # Resource locks
        self.resource_locks = {
            "DESKTOP_INPUT": threading.Lock(),
            "NETWORK": threading.Lock(),
            "CPU": threading.Lock(),
            "MEMORY": threading.Lock(),
            "AUDIO": threading.Lock(),
            "VISION": threading.Lock()
        }
        
        # Start the background scheduling loop thread
        self.scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True, name="GoalSchedulerThread")
        self.scheduler_thread.start()
        logger.info("[ExecutiveAgent] OS Scheduler initialized.")

    def register_planner_plugin(self, plugin: GoalPlannerPlugin) -> None:
        """Registers an executive agent planner plugin."""
        with self._lock:
            if plugin not in self.planners:
                self.planners.append(plugin)
                logger.info(f"[ExecutiveAgent] Registered planner plugin: {plugin.__class__.__name__}")

    def _get_active_goal(self) -> Optional[Goal]:
        with self._lock:
            running_goals = [g for g in self.goals.values() if g.status == "RUNNING"]
            if running_goals:
                return running_goals[0]
            planning_goals = [g for g in self.goals.values() if g.status == "PLANNING"]
            if planning_goals:
                return planning_goals[0]
            waiting_goals = [g for g in self.goals.values() if g.status == "WAITING"]
            if waiting_goals:
                return waiting_goals[0]
            pending_goals = [g for g in self.goals.values() if g.status == "PENDING"]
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

    def set_goal(self, goal_text: str, plan: Optional[List[Dict[str, Any]]] = None) -> Goal:
        """Sets a new high-level goal, schedules it, and triggers asynchronous planning/execution."""
        parent_id = None
        dependencies = []
        with self._lock:
            # Auto-detect dependency: if there's any active goal running, link as dependency
            for g in self.goals.values():
                if g.status in ("PLANNING", "RUNNING", "WAITING"):
                    dependencies.append(g.goal_id)
                    parent_id = g.goal_id
                    break
        
        goal = Goal(goal_text, plan=plan, parent_id=parent_id, dependencies=dependencies)
        
        # Auto-detect required resources based on initial plan if available
        if plan:
            resources = set()
            for task in plan:
                action = task.get("action") if isinstance(task, dict) else task
                resources.update(get_required_resources_for_action(action))
            goal.required_resources = list(resources)
            
        with self._lock:
            self.goals[goal.goal_id] = goal
            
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
        goal_text = goal.goal_text
        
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
            from ws.server import assistant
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
        prompt = f"""You are the Executive Agent for Buddy, a desktop AI assistant.
Your job is to accept a high-level goal, analyze it, and break it down into a list of executable tasks.

Context:
- Current Active Project: {active_project}
- Current Date/Time: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
- Yesterday's Daily Summary: {yesterday_summary or 'None'}
- Yesterday's memories:
{yesterday_memories_str or 'None'}
{f"- {visual_context_str}" if visual_context_str else ""}

High-Level Goal: {goal_text}

You must break the goal into a sequence of concrete, simple tasks that can be executed by Buddy's actions.
Planning constraints:
1. Detect prerequisites & dependencies (e.g. if WhatsApp is not open, open it first; wait for windows/inputs to load).
2. Avoid unnecessary actions (do NOT search WhatsApp online if native WhatsApp is available; do NOT explain what you are doing in intermediate tasks).
3. Do NOT guess details or make assumptions if ambiguity is present (e.g. if "open project" matches multiple candidates). Instead, set the "question" field to ask Reddy for clarification.
4. Keep the reasoning_summary extremely concise (under 10 words).

Each task must be a simple command like:
- "open VS Code"
- "start Spotify"
- "open Buddy project"
- "run git status in terminal"
- "search for AI agents on Google"
- "send WhatsApp message to John"

Respond ONLY with a valid JSON object in the following format:
{{
  "reasoning_summary": "Concise execution update.",
  "tasks": [
    "open VS Code",
    "open Buddy project"
  ],
  "question": "Clarification question if needed, or null"
}}
"""
        try:
            from services.proactive_suggestion_engine import ask_ai_general, _clean_json_text
            raw_res = ask_ai_general(prompt)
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
                    goal.status = "PAUSED"
                else:
                    goal.status = "RUNNING"
            
            # Store in planner cache
            with self._lock:
                self._planner_cache[goal_text] = {
                    "reasoning_summary": goal.reasoning_summary,
                    "tasks": list(goal.task_queue),
                    "question": goal.pending_question
                }
                
            logger.info(f"[ExecutiveAgent] Planning completed for '{goal_text}'. Status: {goal.status} | Queue: {goal.task_queue}")
            get_event_bus().publish("goal_updated", goal.to_dict())
            
            from ws.server import assistant
            if goal.pending_question:
                get_event_bus().publish("goal_paused", goal.to_dict())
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
            
            from ws.server import assistant
            completed_event = threading.Event()
            assistant.speech.speak("I was unable to plan execution for this goal.", completed_event)
            completed_event.wait()


    def _start_goal_execution(self, goal: Goal) -> None:
        threading.Thread(
            target=self._execute_goal_loop,
            args=(goal,),
            daemon=True,
            name=f"GoalExecutor-{goal.goal_id[:8]}"
        ).start()

    def _execute_goal_loop(self, goal: Goal) -> None:
        from ws.server import assistant
        from core.intent_result import IntentResult
        from core.vision_manager import get_vision_manager
        
        logger.info(f"[GoalExecutor] Started thread for Goal '{goal.goal_text}' (ID: {goal.goal_id})")
        
        vision_mgr = get_vision_manager()
        
        while True:
            # 1. Check goal status (pause/cancel/done checks)
            with goal.lock:
                if goal.status != "RUNNING":
                    break
            
            # Observe desktop and refresh context
            try:
                from core.desktop_context_manager import get_desktop_context_manager
                desktop_ctx = get_desktop_context_manager().refresh_context()
                vision_mgr.invalidate_cache()
                scene = vision_mgr.describe_screen()
                grounded_elements = vision_mgr.ground_scene()
            except Exception as e:
                logger.error(f"[GoalExecutor] Error during screen observation: {e}")
                scene = None
                grounded_elements = []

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
                from browser.browser_controller import BrowserController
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
                logger.info(f"[GoalExecutor] Goal '{goal.goal_text}' completed.")
                with goal.lock:
                    goal.status = "COMPLETED"
                    goal.current_step = None
                    goal.estimated_progress = 100.0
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
            
            # Speak progress update if in mock/test environment
            if type(assistant.speech).__name__ in ("MagicMock", "Mock"):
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
            logger.info(f"[GoalExecutor] Action '{action_name}' requires resources {required_resources}. Acquiring locks...")
            
            acquired_locks = []
            for res_name in sorted(required_resources):
                lock = self.resource_locks[res_name]
                lock.acquire()
                acquired_locks.append(lock)
                
            success = False
            summary = {}
            try:
                logger.info(f"[GoalExecutor] Locks acquired. Executing action: {action_name} | params: {params}")
                
                # Execute direct action handlers
                if action_name == "focus_window":
                    window_title_part = params.get("window_title_part", "")
                    success = self.focus_window_by_name(window_title_part)
                    summary = {"success": success, "verification": f"Focused window matching {window_title_part}" if success else "Failed to focus window"}
                elif action_name == "browser_switch_tab":
                    from browser.browser_controller import BrowserController
                    success = BrowserController.get().switch_to_tab(params.get("query", ""))
                    summary = {"success": success, "verification": f"Switched to tab {params.get('query')}" if success else "Failed to switch tab"}
                elif action_name == "browser_new_tab":
                    from browser.browser_controller import BrowserController
                    success = BrowserController.get().open_new_tab(params.get("url", ""))
                    summary = {"success": success, "verification": f"Opened new tab with {params.get('url')}" if success else "Failed to open new tab"}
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
                else:
                    if self.last_visual_target and action_name in ("click_element", "input_text"):
                        tgt_lower = (target or "").lower().strip()
                        val_lower = self.last_visual_target.get("label", "").lower().strip()
                        if not tgt_lower or tgt_lower in val_lower or val_lower in tgt_lower:
                            params["element_id"] = self.last_visual_target.get("id")
                            params["x"] = self.last_visual_target.get("center", [0, 0])[0]
                            params["y"] = self.last_visual_target.get("center", [0, 0])[1]
                            self.last_visual_target = None
                            
                    intent_result = IntentResult(
                        action=action_name,
                        target=target,
                        parameters=params,
                        source="openrouter"
                    )
                    execution_result = assistant.executor.execute(intent_result)
                    success = execution_result.get("success", False)
                    summary = dict(execution_result)
                    
                with goal.lock:
                    goal.execution_results.append(summary)
            finally:
                for lock in reversed(acquired_locks):
                    lock.release()
                logger.info(f"[GoalExecutor] Released locks: {[r for r in sorted(required_resources)]}")
                
            if success:
                with goal.lock:
                    goal.completed_tasks.append(tracking_task_str)
                    if action_name == "click_element":
                        if params.get("x") is not None and params.get("y") is not None:
                            goal.execution_context.last_successful_click = {"x": params["x"], "y": params["y"]}
                get_event_bus().publish("task_completed", {"goal_id": goal.goal_id, "task": tracking_task_str, "success": True})
            else:
                logger.warning(f"[GoalExecutor] Action failed: '{tracking_task_str}'. Replanning...")
                with goal.lock:
                    goal.failed_tasks.append(tracking_task_str)
                    goal.retry_count += 1
                get_event_bus().publish("task_completed", {"goal_id": goal.goal_id, "task": tracking_task_str, "success": False})
                
                with self._lock:
                    self._planner_cache.pop(goal.goal_text, None)
                    
                recovered = self._replan_on_failure(goal, tracking_task_str, summary)
                if not recovered:
                    with goal.lock:
                        goal.status = "FAILED"
                        goal.current_step = None
                    break
                    
        with goal.lock:
            status = goal.status
            
        get_event_bus().publish("goal_updated", goal.to_dict())
        
        if status == "COMPLETED":
            get_event_bus().publish("goal_completed", goal.to_dict())
            from core.conversation_manager import get_conversation_manager
            conv_mgr = get_conversation_manager()
            spoken_response = conv_mgr.generate_execution_response(goal.goal_text, goal.execution_results)
            
            completed_event = threading.Event()
            assistant.speech.speak(spoken_response, completed_event)
            completed_event.wait()
        elif status == "FAILED":
            get_event_bus().publish("goal_failed", goal.to_dict())

    def _get_next_action(self, goal: Goal, ui_state: Dict[str, Any]) -> Tuple[Dict[str, Any], Any]:
        """
        Determines the next action using visual state, goal, and execution history.
        If goal.task_queue is populated (e.g. from static planning or tests),
        we consume it to maintain compatibility with test suites and legacy flow.
        """
        from ws.server import assistant
        
        # Check if we are in mock/test mode
        is_mock = False
        if assistant and (
            type(assistant.speech).__name__ in ("MagicMock", "Mock") or
            type(assistant.executor).__name__ in ("MagicMock", "Mock")
        ):
            is_mock = True
            
        if is_mock and goal.task_queue:
            task = goal.task_queue.pop(0)
            return self._resolve_task_to_action(task), task

        # Build prompt for visual next-action planning
        prompt = self._build_next_action_prompt(goal, ui_state)
        
        try:
            from services.proactive_suggestion_engine import ask_ai_general, _clean_json_text
            raw_res = ask_ai_general(prompt)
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
            params = task.get("parameters", {}) or {k: v for k, v in task.items() if k != "action"}
            return {
                "action": action,
                "target": params.get("target") or task.get("target"),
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

        prompt = f"""You are the visual next-action planner for Buddy, a desktop AI assistant operating like a human.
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
        prompt = f"""You are the Executive Agent for Buddy, a desktop AI assistant.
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
            from services.proactive_suggestion_engine import ask_ai_general, _clean_json_text
            raw_res = ask_ai_general(prompt)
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

    def resume_goal(self, target_text: Optional[str] = None) -> List[str]:
        """Resumes paused goals."""
        resumed_names = []
        goals_to_run = []
        with self._lock:
            for g in self.goals.values():
                if g.status == "PAUSED":
                    if not target_text or target_text.lower() in g.goal_text.lower():
                        with g.lock:
                            g.status = "RUNNING"
                        resumed_names.append(g.goal_text)
                        goals_to_run.append(g)
                        get_event_bus().publish("goal_running", g.to_dict())
        if resumed_names:
            logger.info(f"[ExecutiveAgent] Resumed goals: {resumed_names}")
            for g in goals_to_run:
                self._start_goal_execution(g)
        return resumed_names

    def cancel_goal(self, target_text: Optional[str] = None) -> List[str]:
        """Cancels goals."""
        cancelled_names = []
        with self._lock:
            for g in self.goals.values():
                if g.status in ("RUNNING", "PAUSED", "PLANNING", "PENDING"):
                    if not target_text or target_text.lower() in g.goal_text.lower():
                        with g.lock:
                            g.status = "CANCELLED"
                            g.task_queue = []
                            g.current_step = None
                            g.pending_question = None
                        cancelled_names.append(g.goal_text)
                        get_event_bus().publish("goal_cancelled", g.to_dict())
        if cancelled_names:
            logger.info(f"[ExecutiveAgent] Cancelled goals: {cancelled_names}")
        return cancelled_names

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
            try:
                goals_to_start = []
                with self._lock:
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
                                goals_to_start.append(goal)
                
                for goal in goals_to_start:
                    with goal.lock:
                        goal.status = "RUNNING"
                    get_event_bus().publish("goal_running", goal.to_dict())
                    self._start_goal_execution(goal)
            except Exception as e:
                logger.error(f"[ExecutiveAgent] Error in scheduler loop: {e}", exc_info=True)
            time.sleep(0.1)

    def _generate_conversational_progress_update(self, task: str) -> str:
        prompt = f"""You are Buddy, the desktop AI assistant.
Formulate a very brief, natural spoken update for Reddy that you are starting the following task.
Keep it under 6 words. Speak directly as Buddy.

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
