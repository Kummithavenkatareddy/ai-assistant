import pystray
from PIL import Image

from logs.logger import logger
from services.assistant_manager import AssistantManager


class TrayService:
    """Manages the system tray icon and its context menu."""
    
    def __init__(self, assistant_manager: AssistantManager) -> None:
        self.assistant = assistant_manager
        self.icon = None

    def start(self) -> None:
        """Starts the pystray icon. Blocks the calling thread."""
        try:
            image = Image.open("assets/icon.ico")
        except Exception as exc:
            logger.warning(f"Failed to load assets/icon.ico: {exc}. Using fallback.")
            image = Image.new('RGB', (64, 64), color=(30, 136, 229))

        menu = pystray.Menu(
            pystray.MenuItem("Settings", self.on_settings),
            pystray.MenuItem("Logs", self.on_logs),
            pystray.MenuItem("Quit", self.on_quit)
        )
        self.icon = pystray.Icon("Buddy", image, "Buddy AI Assistant", menu)
        
        logger.info("[TrayService] Starting system tray icon loop...")
        self.icon.run()

    def on_settings(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        """Launch the settings window."""
        try:
            from ui.settings_window import show_settings_window
            # Note: tkinter should ideally run on the main thread, 
            # but pystray's callbacks run on a separate thread.
            # However, since this is a simple app, launching Tkinter from here might work,
            # or it might complain. We will test it.
            show_settings_window(self.assistant.config)
        except Exception as exc:
            logger.error(f"Failed to open Settings: {exc}")

    def on_logs(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        """Launch the log viewer window."""
        try:
            from ui.log_viewer import show_log_viewer
            show_log_viewer()
        except Exception as exc:
            logger.error(f"Failed to open Logs: {exc}")

    def on_quit(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        """Shutdown the application cleanly."""
        logger.info("[TrayService] User requested quit.")
        self.assistant.stop()
        icon.stop()
