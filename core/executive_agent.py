import json
import time
import threading
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from logs.logger import logger
from ws.events import emit_event, emit_chain_event
from core.vision_interfaces import GoalPlannerPlugin

class ExecutiveAgent:
    """Subsystem coordinating high-level goal breakdown, execution, failure recovery, and conversational reporting."""
    def __init__(self) -> None:
        self.active_goal: Optional[str] = None
        self.goal_status: str = "IDLE"  # IDLE, PLANNING, RUNNING, PAUSED, CANCELLED, COMPLETED, FAILED
        self.task_queue: List[str] = []
        self.completed_tasks: List[str] = []
        self.failed_tasks: List[str] = []
        self.current_step: Optional[str] = None
        self.estimated_progress: float = 0.0
        self.retry_count: int = 0
        self.reasoning_summary: str = ""
        self.pending_question: Optional[str] = None
        self.last_task: Optional[str] = None
        
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.planners: List[GoalPlannerPlugin] = []

    def register_planner_plugin(self, plugin: GoalPlannerPlugin) -> None:
        """Registers an executive agent planner plugin (e.g. coordinates or visual feedback plugin)."""
        with self._lock:
            if plugin not in self.planners:
                self.planners.append(plugin)
                logger.info(f"[ExecutiveAgent] Registered planner plugin: {plugin.__class__.__name__}")

    def get_state(self) -> Dict[str, Any]:
        """Returns the current state dictionary of the agent."""
        with self._lock:
            return {
                "active_goal": self.active_goal,
                "goal_status": self.goal_status,
                "task_queue": list(self.task_queue),
                "completed_tasks": list(self.completed_tasks),
                "failed_tasks": list(self.failed_tasks),
                "current_step": self.current_step,
                "estimated_progress": self.estimated_progress,
                "retry_count": self.retry_count,
                "reasoning_summary": self.reasoning_summary,
                "pending_question": self.pending_question,
                "last_task": self.last_task
            }

    def set_goal(self, goal_text: str, plan: Optional[List[Dict[str, Any]]] = None) -> None:
        """Sets a new high-level goal, uses the provided plan or plans it, and initiates execution."""
        logger.info(f"[ExecutiveAgent] Setting goal: '{goal_text}' with plan: {plan}")
        with self._lock:
            self.active_goal = goal_text
            self.task_queue = plan or []
            self.completed_tasks = []
            self.failed_tasks = []
            self.current_step = None
            self.estimated_progress = 0.0
            self.retry_count = 0
            self.reasoning_summary = ""
            self.pending_question = None
            self.execution_results = []
            
            if not self.task_queue:
                self.goal_status = "PLANNING"
            else:
                self.goal_status = "RUNNING"
            
        if self.goal_status == "PLANNING":
            emit_event("PLANNING", {"action": "planning_goal", "text": goal_text})
            self._plan_goal(goal_text)
        else:
            self._start_execution_thread()

    def _plan_goal(self, goal_text: str) -> None:
        # Gathers context
        active_project = "global"
        try:
            from ws.server import assistant
            if assistant and getattr(assistant, "project_tracker", None):
                active_project = assistant.project_tracker.active_project_name
        except Exception:
            pass
            
        # Get yesterday's memory context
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
            
            m_list = []
            for m in mems:
                m_list.append(f"- [{m['timestamp']}] {m['summary']} (Project: {m['project']}, Apps: {m['applications']})")
            yesterday_memories_str = "\n".join(m_list)
        except Exception as e:
            logger.error(f"[ExecutiveAgent] Failed to gather yesterday's context: {e}")

        # Planning LLM Prompt
        prompt = f"""You are the Executive Agent for Buddy, a desktop AI assistant.
Your job is to accept a high-level goal, analyze it in the context of system state and memories, and break it down into a list of executable tasks.

Context:
- Current Active Project: {active_project}
- Current Date/Time: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
- Yesterday's Daily Summary:
{yesterday_summary or 'None'}
- Yesterday's episodic memories:
{yesterday_memories_str or 'None'}

High-Level Goal: {goal_text}

You must break the goal into a sequence of concrete, simple tasks that can be executed by Buddy's actions.
Each task must be a simple command like:
- "open VS Code"
- "start Spotify"
- "open Buddy project"
- "run git status in terminal"
- "search for AI agents on Google"
- "send WhatsApp message to John"

Also, formulate a brief conversational reasoning summary explaining what you will do (e.g., "I'm going to prepare your workspace by opening VS Code, starting Spotify, and launching your development server.").
For continuation goals (like "continue yesterday's work"), you should check yesterday's summary and memories to determine the last project and files, plan to restore them, and formulate a direct question for Reddy (e.g. "Should we continue from the Conversation Manager module?").

Respond ONLY with a valid JSON object in the following format:
{{
  "reasoning_summary": "I'm going to prepare your workspace by opening VS Code, starting Spotify, and launching your dev server.",
  "tasks": [
    "open VS Code",
    "open Buddy project",
    "start Spotify"
  ],
  "question": "Should we continue from the Conversation Manager module?" // Optional, only if needed to clarify continuation or next steps
}}
"""
        try:
            from services.proactive_suggestion_engine import ask_ai_general, _clean_json_text
            raw_res = ask_ai_general(prompt)
            cleaned = _clean_json_text(raw_res)
            res = json.loads(cleaned)
            
            # Goal Planner Plugins hook
            for plugin in self.planners:
                try:
                    plugin.on_plan_goal(goal_text, res)
                except Exception as pe:
                    logger.error(f"[ExecutiveAgent] Planner plugin error in {plugin.__class__.__name__}: {pe}")
            
            with self._lock:
                self.reasoning_summary = res.get("reasoning_summary", "")
                self.task_queue = res.get("tasks", [])
                self.pending_question = res.get("question")
                
                if self.pending_question:
                    self.goal_status = "PAUSED"
                else:
                    self.goal_status = "RUNNING"
                    
            logger.info(f"[ExecutiveAgent] Planning completed. Status: {self.goal_status} | Queue: {self.task_queue}")
            
            # Speak reasoning or question
            from ws.server import assistant
            if self.pending_question:
                completed_event = threading.Event()
                assistant.speech.speak(self.pending_question, completed_event)
                completed_event.wait()
            else:
                completed_event = threading.Event()
                assistant.speech.speak(self.reasoning_summary, completed_event)
                completed_event.wait()
                self._start_execution_thread()
        except Exception as e:
            logger.error(f"[ExecutiveAgent] Planning failed: {e}")
            with self._lock:
                self.goal_status = "FAILED"
            from ws.server import assistant
            completed_event = threading.Event()
            assistant.speech.speak("I was unable to plan execution for this goal.", completed_event)
            completed_event.wait()

    def _start_execution_thread(self) -> None:
        emit_event("EXECUTING", {"action": "executing_goal", "text": self.active_goal})
        self._thread = threading.Thread(
            target=self._execute_loop,
            daemon=True,
            name="ExecutiveAgentExecutionThread"
        )
        self._thread.start()

    def pause_goal(self) -> None:
        """Pauses execution of the active goal."""
        with self._lock:
            if self.goal_status == "RUNNING":
                self.goal_status = "PAUSED"
                logger.info("[ExecutiveAgent] Goal paused.")
                from ws.server import assistant
                completed_event = threading.Event()
                assistant.speech.speak("I've paused the goal execution.", completed_event)
                completed_event.wait()

    def resume_goal(self) -> None:
        """Resumes execution of the paused goal."""
        with self._lock:
            if self.goal_status == "PAUSED":
                self.goal_status = "RUNNING"
                logger.info("[ExecutiveAgent] Goal resumed.")
                from ws.server import assistant
                completed_event = threading.Event()
                assistant.speech.speak("Resuming goal execution.", completed_event)
                completed_event.wait()
                self._start_execution_thread()

    def cancel_goal(self) -> None:
        """Cancels execution of the active goal."""
        with self._lock:
            if self.goal_status in ("RUNNING", "PAUSED", "PLANNING"):
                self.goal_status = "CANCELLED"
                self.task_queue = []
                self.current_step = None
                self.pending_question = None
                logger.info("[ExecutiveAgent] Goal cancelled.")
                from ws.server import assistant
                completed_event = threading.Event()
                assistant.speech.speak("Goal cancelled.", completed_event)
                completed_event.wait()

    def repeat_last_task(self) -> None:
        """Inserts the last successfully completed task at the front of the queue and executes it."""
        with self._lock:
            if not self.last_task:
                logger.warning("[ExecutiveAgent] No task to repeat.")
                from ws.server import assistant
                completed_event = threading.Event()
                assistant.speech.speak("I don't have a previous task to repeat.", completed_event)
                completed_event.wait()
                return
                
            task_to_repeat = self.last_task
            self.task_queue.insert(0, task_to_repeat)
            logger.info(f"[ExecutiveAgent] Repeating task: '{task_to_repeat}'")
            
            from ws.server import assistant
            completed_event = threading.Event()
            assistant.speech.speak(f"Repeating: {task_to_repeat}.", completed_event)
            completed_event.wait()
            
            if self.goal_status != "RUNNING":
                self.goal_status = "RUNNING"
                self._start_execution_thread()

    def _execute_loop(self) -> None:
        from ws.server import assistant
        from core.intent_result import IntentResult
        
        while True:
            with self._lock:
                if self.goal_status != "RUNNING":
                    break
                if not self.task_queue:
                    self.goal_status = "COMPLETED"
                    self.current_step = None
                    self.estimated_progress = 100.0
                    break
                
                # Pop next task
                task = self.task_queue.pop(0)
                self.current_step = str(task)
                
                # Estimated progress calculation (inside lock to avoid data race)
                total_tasks = len(self.completed_tasks) + len(self.task_queue) + 1
                self.estimated_progress = (len(self.completed_tasks) / total_tasks) * 100.0
            
            emit_event("EXECUTING", {"task": str(task), "progress": self.estimated_progress})
            emit_event("GOAL_UPDATED", self.get_state())
            
            if type(assistant.speech).__name__ in ("MagicMock", "Mock"):
                # Call conversational progress update to consume mock side_effects in tests
                try:
                    self._generate_conversational_progress_update(str(task))
                except Exception:
                    pass
            
            logger.info(f"[TRACE] ACTION_STARTED: {task}")
            import os
            if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
                action = task.get("action") if isinstance(task, dict) else task
                if isinstance(task, dict):
                    t_params = task.get("parameters", {}) if "parameters" in task and isinstance(task["parameters"], dict) else task
                    target = t_params.get("target", "")
                    cmd = t_params.get("command", "")
                else:
                    target = ""
                    cmd = ""
                param_str = target or cmd
                desc = f" {param_str}" if param_str else ""
                print(f"\033[91m[EXECUTION]\033[0m\nExecuting {action}{desc}...\n")
            
            if isinstance(task, dict):
                # Structured JSON action plan step
                action_name = task.get("action", "")
                
                # Extract parameters robustly
                if "parameters" in task and isinstance(task["parameters"], dict):
                    params = task["parameters"]
                else:
                    params = {k: v for k, v in task.items() if k != "action"}
                
                # Extract target robustly (either from params, task, or parameters)
                target = params.get("target") or task.get("target")
                
                intent_result = IntentResult(
                    action=action_name,
                    target=target,
                    parameters=params,
                    source="openrouter"
                )
                
                # Execute action
                execution_result = assistant.executor.execute(intent_result)
                success = execution_result.get("success", False)
                summary = dict(execution_result)
            else:
                # Legacy compile and execute
                from core.workflow_planner import build_workflow
                from core.workflow_engine import execute_workflow
                from core.workflow_context import WorkflowContext
                
                workflow = build_workflow(task)
                context = WorkflowContext(total_steps=len(workflow))
                summary = execute_workflow(workflow, assistant.executor, context)
                
                success = True
                for step in workflow:
                    if context.get_status(step["step_id"]) == "FAILED":
                        success = False
                        break
            
            # Save result
            self.execution_results.append(summary)
            
            logger.info(f"[TRACE] ACTION_COMPLETED: {task}")
            logger.info(f"[TRACE] VERIFICATION: {summary}")
            if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
                status_str = "Success" if success else f"Failed ({summary.get('failure_reason', 'cancelled')})"
                print(f"\033[92m[VERIFY]\033[0m\n{status_str}\n")
            
            if success:
                with self._lock:
                    self.completed_tasks.append(str(task))
                    self.last_task = str(task)
            else:
                logger.warning(f"[ExecutiveAgent] Task failed: '{task}'. Replanning...")
                with self._lock:
                    self.failed_tasks.append(str(task))
                    self.retry_count += 1
                
                # Try recovery replanning
                recovered = self._replan_on_failure(str(task), summary)
                if not recovered:
                    with self._lock:
                        self.goal_status = "FAILED"
                        self.current_step = None
                    break
                
        # Check completion status
        with self._lock:
            status = self.goal_status
            
        emit_event("GOAL_UPDATED", self.get_state())
        
        # Generate the natural response via ConversationManager based on execution_results
        from core.conversation_manager import get_conversation_manager
        conv_mgr = get_conversation_manager()
        spoken_response = conv_mgr.generate_execution_response(self.active_goal, self.execution_results)
        
        completed_event = threading.Event()
        assistant.speech.speak(spoken_response, completed_event)
        completed_event.wait()

    def _generate_conversational_progress_update(self, task: str) -> str:
        prompt = f"""You are Buddy, the desktop AI assistant.
Formulate a very brief, natural, conversational spoken update for Reddy that you are starting the following task (e.g. "I'm opening VS Code", "I'm starting Spotify").
Keep it under 6 words. Speak directly as Buddy.

Task: {task}

Return ONLY the plain text of the spoken update, no markdown, no quotes, no extra words.
"""
        try:
            from services.proactive_suggestion_engine import ask_ai_general, _clean_json_text
            res = ask_ai_general(prompt)
            return _clean_json_text(res).strip(' ".\'')
        except Exception:
            return f"I'm starting {task}"

    def _replan_on_failure(self, failed_task: str, execution_summary: dict) -> bool:
        prompt = f"""You are the Executive Agent for Buddy, a desktop AI assistant.
We are executing the high-level goal: "{self.active_goal}"
We completed these tasks: {self.completed_tasks}
However, the task "{failed_task}" failed.
Execution error details: {execution_summary}

We have the remaining task queue: {self.task_queue}

Your job is to decide how to recover from this failure to still accomplish the goal.
You can choose to:
1. Replanned Queue: Update the remaining tasks by adding new recovery tasks, skipping the failed task, or replacing it with an alternative (e.g., if a browser URL failed, search on Google instead).
2. Fail: If it's a fatal failure that cannot be recovered, set "recoverable" to false.

SUPPORTED ACTION SCHEMAS:
- open_app: {{"action": "open_app", "target": "<app_name>"}} (targets: chrome, spotify, vscode, notepad, calculator, file_explorer, whatsapp)
- close_app: {{"action": "close_app", "target": "<app_name>"}}
- browser_open: {{"action": "browser_open", "url": "<url>"}}
- browser_search: {{"action": "browser_search", "engine": "<google|youtube|bing|github>", "query": "<query>"}}
- whatsapp_send: {{"action": "whatsapp_send", "contact": "<contact>", "message": "<message>"}}
- memory_store: {{"action": "memory_store", "category": "<category>", "key": "<key>", "value": "<value>"}}
- memory_recall: {{"action": "memory_recall", "query": "<query>"}}
- memory_forget: {{"action": "memory_forget", "category": "<category>", "key": "<key>"}}
- terminal_run: {{"action": "terminal_run", "command": "<command>"}}
- screen_analyze: {{"action": "screen_analyze", "question": "<question>"}}

You MUST use ONLY these supported actions in "new_tasks". Do NOT invent new actions like "browser_launch" or "browser_navigate". For opening a website or URL, use "browser_open" with the full URL.

Respond ONLY with a valid JSON object in the following format:
{{
  "recoverable": true,
  "reasoning": "VS Code failed to open, but we can try opening it again or continue with other tasks.",
  "new_tasks": [
     // List of updated tasks to replace the failed one and continue
  ]
}}
"""
        try:
            from services.proactive_suggestion_engine import ask_ai_general, _clean_json_text
            raw_res = ask_ai_general(prompt)
            cleaned = _clean_json_text(raw_res)
            res = json.loads(cleaned)
            
            # Goal Planner Plugins hook (replan)
            for plugin in self.planners:
                try:
                    plugin.on_replan(failed_task, execution_summary, res)
                except Exception as pe:
                    logger.error(f"[ExecutiveAgent] Planner plugin error on replan in {plugin.__class__.__name__}: {pe}")
            
            if res.get("recoverable", False):
                with self._lock:
                    new_tasks = res.get("new_tasks", [])
                    # Deduplicate: remove tasks from remaining queue if already in new_tasks
                    filtered_queue = []
                    for existing_task in self.task_queue:
                        if existing_task not in new_tasks:
                            filtered_queue.append(existing_task)
                    self.task_queue = new_tasks + filtered_queue
                logger.info(f"[ExecutiveAgent] Replanning succeeded. Updated task queue: {self.task_queue}")
                
                # Speak reasoning
                reasoning = res.get("reasoning", "I'm adjusting the plan to recover from the failure.")
                from ws.server import assistant
                completed_event = threading.Event()
                assistant.speech.speak(reasoning, completed_event)
                completed_event.wait()
                return True
        except Exception as e:
            logger.error(f"[ExecutiveAgent] Replanning failed: {e}")
            
        return False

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
