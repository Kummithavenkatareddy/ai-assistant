"""
Canonical Desktop Execution Driver Package for Sam V2.
Migrated and canonicalized in Phase E6.
"""

from capabilities.desktop.router import (
    AutomationAction,
    AutomationContext,
    AutomationCapability,
    AutomationRegistry,
    DesktopAutomationRouter,
    ExecutionCoordinator,
)
from capabilities.desktop.window import WindowController
from capabilities.desktop.keyboard import KeyboardController
from capabilities.desktop.mouse import MouseController, calculate_bezier_points
from capabilities.desktop.safety import SafetyGuard
from capabilities.desktop.validator import ActionValidator
from capabilities.desktop.rollback import RollbackManager
from capabilities.desktop.queue import AutomationQueue
from capabilities.desktop.engine import AutomationEngine, get_automation_engine
from capabilities.desktop.uia import UIAutomationCapability
from capabilities.desktop.vision import VisionAutomationCapability
from capabilities.desktop.whatsapp import WhatsAppCapability
from capabilities.desktop.native import (
    ChromeAutomation,
    VSCodeAutomation,
    ExplorerAutomation,
    WindowControlCapability,
    AppLaunchCapability,
    KeyboardMediaCapability,
)

__all__ = [
    "AutomationAction",
    "AutomationContext",
    "AutomationCapability",
    "AutomationRegistry",
    "DesktopAutomationRouter",
    "ExecutionCoordinator",
    "WindowController",
    "KeyboardController",
    "MouseController",
    "calculate_bezier_points",
    "SafetyGuard",
    "ActionValidator",
    "RollbackManager",
    "AutomationQueue",
    "AutomationEngine",
    "get_automation_engine",
    "UIAutomationCapability",
    "VisionAutomationCapability",
    "WhatsAppCapability",
    "ChromeAutomation",
    "VSCodeAutomation",
    "ExplorerAutomation",
    "WindowControlCapability",
    "AppLaunchCapability",
    "KeyboardMediaCapability",
]
