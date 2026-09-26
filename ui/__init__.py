"""
UI Package for Sam AI Assistant.
"""

def __getattr__(name: str):
    if name in ("SamMainWindow", "start_app", "start_gui"):
        from ui.window import SamMainWindow
        from ui.app import start_app
        start_gui = start_app
        mapping = {
            "SamMainWindow": SamMainWindow,
            "start_app": start_app,
            "start_gui": start_gui,
        }
        return mapping[name]
    elif name == "SamVisualizerWidget":
        from ui.widgets.sam_visualizer import SamVisualizerWidget
        return SamVisualizerWidget
    elif name in ("UIController", "CommandController", "AudioController"):
        from ui.controllers.ui_controller import UIController
        from ui.controllers.command_controller import CommandController
        from ui.controllers.audio_controller import AudioController
        return {
            "UIController": UIController,
            "CommandController": CommandController,
            "AudioController": AudioController,
        }[name]
    elif name == "get_ui_event_bus":
        from ui.events.event_bus import get_ui_event_bus
        return get_ui_event_bus
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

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
