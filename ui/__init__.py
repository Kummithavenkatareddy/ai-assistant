"""
UI Package for Sam AI Assistant.
"""

from ui.window import SamMainWindow
from ui.app import start_app
from ui.widgets.sam_visualizer import SamVisualizerWidget
from ui.controllers.ui_controller import UIController
from ui.controllers.command_controller import CommandController
from ui.controllers.audio_controller import AudioController
from ui.events.event_bus import get_ui_event_bus

# Compatibility aliases
start_gui = start_app

__all__ = [
    "SamMainWindow",
    "start_app",
    "start_gui",
    "SamVisualizerWidget",
    "UIController",
    "CommandController",
    "AudioController",
    "get_ui_event_bus",
]
