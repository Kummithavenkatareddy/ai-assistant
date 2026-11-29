"""
Canonical Rollback Manager module for Sam V2.
Migrated to execution/drivers/desktop/rollback.py during Phase E6.
Logs changes and executes undo operations (Ctrl+Z, Ctrl+Shift+T, moving files back) on request or failure.
"""

import shutil
import os
from typing import List, Dict, Any
import logging

logger = logging.getLogger(__name__)


class RollbackManager:
    """Manages visual changes and execution undo transaction boundaries."""

    def __init__(self, keyboard_controller):
        self.keyboard = keyboard_controller
        # Transaction history for rollbacks
        self.history: List[Dict[str, Any]] = []

    def log_action(self, action_type: str, parameters: Dict[str, Any]) -> None:
        """Stores the execution footprint details to build rollback plan."""
        self.history.append({
            "action": action_type,
            "params": dict(parameters)
        })

    def execute_rollback(self) -> bool:
        """Attempts to rollback the last logged execution action."""
        if not self.history:
            logger.info("[RollbackManager] No actions logged in history transaction stack.")
            return False

        last = self.history.pop()
        action = last["action"]
        params = last["params"]

        logger.info(f"[RollbackManager] Executing rollback for last action '{action}'...")

        try:
            if action == "input_text":
                # Undo text typing using backspace or Ctrl+A + Backspace
                self.keyboard.send_shortcut(["ctrl", "a"])
                self.keyboard.press_key("backspace")
                return True

            elif action == "browser_open":
                # Undo page navigation / tab open using Ctrl+W
                self.keyboard.send_shortcut(["ctrl", "w"])
                return True

            elif action == "close_app":
                # Reopen closed tab / window using recovery shortcut or restart
                self.keyboard.send_shortcut(["ctrl", "shift", "t"])
                return True

            elif action == "click_element":
                # Click has no deterministic undo state, send Esc or general cancel
                self.keyboard.press_key("esc")
                return True

            elif action == "file_move":
                # Move file back from destination to source bounds
                src = params.get("source")
                dst = params.get("destination")
                if src and dst and os.path.exists(dst):
                    shutil.move(dst, src)
                    logger.info(f"[RollbackManager] Successfully moved file back from {dst} to {src}")
                    return True
        except Exception as e:
            logger.error(f"[RollbackManager] Rollback failed for action '{action}': {e}")

        return False


__all__ = ["RollbackManager"]
