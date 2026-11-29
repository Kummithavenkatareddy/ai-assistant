"""Canonical Terminal Capability Package (Phase 9R-C8)."""

from capabilities.terminal.capability import get_terminal_capability
from capabilities.terminal.driver import evaluate_risk, execute_command, kill_process_tree
from capabilities.terminal.tools import TerminalExecuteTool
from capabilities.terminal.verification import TerminalVerifier

__all__ = [
    "get_terminal_capability",
    "evaluate_risk",
    "execute_command",
    "kill_process_tree",
    "TerminalExecuteTool",
    "TerminalVerifier",
]
