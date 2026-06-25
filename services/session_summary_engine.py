import json
from datetime import datetime
from logs.logger import logger
from memory.memory_manager import get_memory
from services.proactive_suggestion_engine import ask_ai_general, _clean_json_text

class SessionSummaryEngine:
    @staticmethod
    def generate_summary(start_time: float, active_project: str = "global") -> None:
        """
        Gathers command execution logs from start_time to now.
        Prompts LLM to build session summary.
        Saves summary in session_summaries database table.
        """
        db = get_memory()
        
        # 1. Fetch commands run since start_time
        try:
            start_dt_str = datetime.fromtimestamp(start_time).strftime("%Y-%m-%d %H:%M:%S")
            with db._db.conn() as c:
                rows = c.execute(
                    "SELECT * FROM history WHERE timestamp >= ? ORDER BY timestamp ASC",
                    (start_dt_str,)
                ).fetchall()
            session_history = [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[SummaryEngine] Failed to query history for summary: {e}")
            session_history = []
            
        if not session_history:
            logger.info("[SummaryEngine] No commands run in this session. Skipping session summary.")
            return
            
        # Format session logs for LLM
        logs_str = ""
        for entry in session_history:
            logs_str += f"- Time: {entry.get('timestamp')}, Command: '{entry.get('command')}', Action: '{entry.get('action')}', Result: '{entry.get('result')}'\n"
            
        # Get tasks status for context
        tasks = db.get_project_tasks(active_project)
        tasks_str = ""
        for t in tasks:
            tasks_str += f"- Task: '{t.get('task_text')}', Status: '{t.get('status')}'\n"
            
        prompt = f"""You are the session summary engine for the Buddy Assistant.
Analyze the user's commands and system actions from today's work session and generate a structured summary.

Work Session logs:
{logs_str}

Current project tasks list for '{active_project}':
{tasks_str}

Based on these logs, please identify:
1. What was achieved / completed today.
2. What are the outstanding / unfinished tasks.
3. What is the single next suggested task Reddy should continue with.

Your summary must be professional, brief, and concise. Address the user as "Reddy".

Respond ONLY with a valid JSON object in the following format:
{{
  "summary_text": "Today we worked on desktop migration. We successfully completed Conversation Mode and proactive suggestions, and fixed the wake-word timeout issue.",
  "achievements": [
    "Implemented conversation mode back-and-forth flow",
    "Added proactive suggestions engine with safety overrides",
    "Fixed wake-word timeout bug"
  ],
  "next_suggested_task": "Implement project memory layer"
}}
"""
        try:
            logger.info("[SummaryEngine] Generating session summary via LLM...")
            raw_res = ask_ai_general(prompt)
            cleaned = _clean_json_text(raw_res)
            result = json.loads(cleaned)
            
            summary_text = result.get("summary_text", "")
            achievements = result.get("achievements", [])
            next_suggested_task = result.get("next_suggested_task", "")
            
            if summary_text:
                # Save to database
                db.add_session_summary(summary_text, achievements, next_suggested_task)
                
                # Also save achievements as working memories
                for ach in achievements:
                    db.add_working_memory(
                        content=f"Achievement: {ach}",
                        project_name=active_project,
                        importance=7.5
                    )
                    
                # Update next suggested task inside project tasks
                if next_suggested_task and active_project != "global":
                    existing_tasks = [t["task_text"].lower() for t in tasks]
                    if next_suggested_task.lower() not in existing_tasks:
                        db.add_project_task(active_project, next_suggested_task)
                        
                logger.info("[SummaryEngine] Session summary saved successfully.")
        except Exception as e:
            logger.error(f"[SummaryEngine] Failed to generate/save session summary: {e}")
