"""
Sam Desktop Application Entry Point.
"""

import sys
import threading
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from logs.logger import logger
from ui.window import SamMainWindow


def start_app(assistant=None, shutdown_event: threading.Event = None) -> int:
    """
    Launches the Sam Desktop Control Center application.
    """
    logger.info("[UI_APP] Launching Sam Desktop Control Center...")
    shutdown_evt = shutdown_event or threading.Event()

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Sam AI Assistant")

    window = SamMainWindow(assistant=assistant, shutdown_event=shutdown_evt)
    window.show()

    # Timer to allow Python Ctrl+C signal handling in Windows
    sig_timer = QTimer()
    sig_timer.timeout.connect(lambda: None)
    sig_timer.start(500)

    logger.info("[UI_APP] Entering Qt Event Loop.")
    try:
        return app.exec()
    finally:
        shutdown_evt.set()
        logger.info("[UI_APP] Qt Event Loop exited.")
