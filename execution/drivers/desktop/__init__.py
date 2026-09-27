"""
Canonical Desktop Execution Driver Package for Sam V2.
Migrated and canonicalized in Phase E6.
"""

from execution.drivers.desktop.router import (
    AutomationAction,
    AutomationContext,
    AutomationCapability,
    AutomationRegistry,
    DesktopAutomationRouter,
    ExecutionCoordinator,
)
from execution.drivers.desktop.window import WindowController
from execution.drivers.desktop.keyboard import KeyboardController
from execution.drivers.desktop.mouse import MouseController, calculate_bezier_points
from execution.drivers.desktop.safety import SafetyGuard
from execution.drivers.desktop.validator import ActionValidator
from execution.drivers.desktop.rollback import RollbackManager
from execution.drivers.desktop.queue import AutomationQueue
from execution.drivers.desktop.engine import AutomationEngine, get_automation_engine
from execution.drivers.desktop.uia import UIAutomationCapability
from execution.drivers.desktop.vision import VisionAutomationCapability
from execution.drivers.desktop.whatsapp import WhatsAppCapability
from execution.drivers.desktop.native import (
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
