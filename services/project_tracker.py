import win32gui
from logs.logger import logger
from memory.memory_manager import get_memory

class ProjectTracker:
    def __init__(self) -> None:
        self.active_project_name = "global"
        
    def resolve_active_project(self) -> str:
        """
        Attempts to resolve the active project based on open IDE windows.
        If a VS Code/Cursor window matches a project, sets it as active.
        """
        try:
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                title = win32gui.GetWindowText(hwnd)
                title_lower = title.lower()
                if "visual studio code" in title_lower or "cursor" in title_lower or "pycharm" in title_lower:
                    parts = title.split(" - ")
                    if len(parts) >= 2:
                        folder_name = parts[-2].strip()
                        if folder_name and folder_name != self.active_project_name:
                            self.set_active_project(folder_name)
        except Exception as e:
            logger.warning(f"[ProjectTracker] Error auto-resolving project: {e}")
        return self.active_project_name

    def set_active_project(self, name: str) -> None:
        if not name:
            name = "global"
        name = name.strip()
        self.active_project_name = name
        
        # Register/ensure project exists in DB
        db = get_memory()
        proj = db.get_project(name)
        if not proj:
            db.add_project(name, "No active objective set.")
        logger.info(f"[ProjectTracker] Active project set to: {name}")

    def get_active_project_status(self) -> dict:
        """
        Gathers details on the currently active project: goals, progress, open tasks.
        """
        db = get_memory()
        self.resolve_active_project()
        
        proj = db.get_project(self.active_project_name)
        objective = proj.get("objective", "") if proj else "No active objective set."
        
        tasks = db.get_project_tasks(self.active_project_name)
        
        pending_tasks = [t["task_text"] for t in tasks if t["status"] == "pending"]
        completed_tasks = [t["task_text"] for t in tasks if t["status"] == "completed"]
        
        recent_changes = completed_tasks[-5:] if completed_tasks else []
        next_step = pending_tasks[0] if pending_tasks else "No pending tasks. Add some goals!"
        
        return {
            "name": self.active_project_name,
            "objective": objective,
            "recent_changes": recent_changes,
            "open_issues": pending_tasks,
            "next_suggested_steps": next_step
        }
