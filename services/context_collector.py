import os
import time
from datetime import datetime
from typing import Dict, Any, List
import win32gui
import win32process
import win32api
from logs.logger import logger
from memory.memory_manager import get_memory

class SystemContextCollector:
    def __init__(self, assistant_start_time: float) -> None:
        self.assistant_start_time = assistant_start_time

    def get_time_of_day(self) -> str:
        hour = datetime.now().hour
        if 5 <= hour < 12:
            return "morning"
        elif 12 <= hour < 17:
            return "afternoon"
        elif 17 <= hour < 21:
            return "evening"
        else:
            return "night"

    def get_visible_windows(self) -> List[str]:
        def enum_windows_callback(hwnd, titles):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if title and len(title.strip()) > 0:
                    titles.append(title)
        titles = []
        win32gui.EnumWindows(enum_windows_callback, titles)
        return titles

    def collect(self) -> Dict[str, Any]:
        """Gathers Date, Time, Uptime, Open applications, running IDEs, active workspace, and recent history."""
        now = datetime.now()
        
        # 1. System & Assistant Uptime
        try:
            system_uptime = win32api.GetTickCount() / 1000.0
        except Exception:
            system_uptime = 0.0
            
        assistant_uptime = time.time() - self.assistant_start_time
        
        # 2. Enumerate visible windows
        open_windows = []
        try:
            open_windows = self.get_visible_windows()
        except Exception as e:
            logger.warning(f"[ContextCollector] Failed to list visible windows: {e}")
            
        # 3. Determine foreground application
        foreground_app = ""
        try:
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                foreground_app = win32gui.GetWindowText(hwnd)
        except Exception as e:
            logger.warning(f"[ContextCollector] Failed to get foreground window text: {e}")

        # 4. Running IDEs
        running_ides = []
        ide_keywords = ["visual studio code", "vscode", "cursor", "pycharm", "intellij", "visual studio"]
        for title in open_windows:
            title_lower = title.lower()
            for kw in ide_keywords:
                if kw in title_lower:
                    if kw == "visual studio code" or kw == "vscode":
                        running_ides.append("VS Code")
                    elif kw == "cursor":
                        running_ides.append("Cursor")
                    elif kw == "pycharm":
                        running_ides.append("PyCharm")
                    elif kw == "intellij":
                        running_ides.append("IntelliJ")
                    elif kw == "visual studio":
                        running_ides.append("Visual Studio")
                    break
        running_ides = list(set(running_ides))

        # 5. Browser activity
        browser_activity = ""
        browser_keywords = ["chrome", "firefox", "edge", "brave", "safari"]
        for title in open_windows:
            title_lower = title.lower()
            for kw in browser_keywords:
                if kw in title_lower:
                    browser_activity = title
                    break
            if browser_activity:
                break

        # 6. Current project
        current_project = os.path.basename(os.getcwd())
        for title in open_windows:
            if "visual studio code" in title.lower() or "cursor" in title.lower():
                parts = title.split(" - ")
                if len(parts) >= 2:
                    current_project = parts[-2]
                    break

        # 7. Recent Interactions
        recent_interactions = []
        try:
            history = get_memory().history.recent(3)
            for entry in history:
                recent_interactions.append({
                    "command": entry.get("command", ""),
                    "action": entry.get("action", ""),
                    "result": entry.get("result", "")
                })
        except Exception as e:
            logger.warning(f"[ContextCollector] Failed to query history logs: {e}")

        # 8. Yesterday's summary from EpisodicMemoryManager
        yesterday_summary = None
        try:
            from memory.episodic_memory import get_episodic_memory_manager
            yesterday_summary = get_episodic_memory_manager().get_yesterday_summary()
        except Exception as e:
            logger.warning(f"[ContextCollector] Failed to fetch yesterday's summary: {e}")

        active_app = "Desktop"
        if foreground_app:
            active_app = foreground_app.split(" - ")[-1] if " - " in foreground_app else foreground_app

        return {
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M:%S"),
            "day_of_week": now.strftime("%A"),
            "system_uptime_sec": system_uptime,
            "assistant_uptime_sec": assistant_uptime,
            "time_of_day": self.get_time_of_day(),
            "foreground_app": foreground_app,
            "active_app": active_app,
            "running_ides": running_ides,
            "browser_activity": browser_activity,
            "current_project": current_project,
            "recent_interactions": recent_interactions,
            "yesterday_summary": yesterday_summary
        }
