"""
Main entry point for Sam AI Assistant (Production Version).
"""

import os
import sys
import time
import threading
import traceback
from dotenv import load_dotenv

load_dotenv()

from logs.logger import logger
from services.assistant_manager import AssistantManager


def _install_exception_hooks() -> None:
    """Installs global uncaught exception handlers for main thread and background threads."""
    def _sys_excepthook(exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return
        tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        logger.error(
            f"[UNHANDLED_EXCEPTION]\n"
            f"thread=\"MainThread\"\n"
            f"exception_type={exc_type.__name__}\n"
            f"message=\"{exc_value}\"\n"
            f"traceback=\n{tb_str}"
        )

    def _threading_excepthook(args):
        if issubclass(args.exc_type, KeyboardInterrupt):
            return
        tb_str = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        thread_name = args.thread.name if args.thread else "UnknownThread"
        logger.error(
            f"[UNHANDLED_EXCEPTION]\n"
            f"thread=\"{thread_name}\"\n"
            f"exception_type={args.exc_type.__name__}\n"
            f"message=\"{args.exc_value}\"\n"
            f"traceback=\n{tb_str}"
        )

    sys.excepthook = _sys_excepthook
    threading.excepthook = _threading_excepthook


def run_terminal_console(shutdown_event: threading.Event, assistant_mgr, pipeline=None) -> None:
    """
    Dedicated terminal console loop.
    Decoupled from application lifetime: EOF or stdin unavailability will NOT terminate Sam.
    """
    from ui.terminal_ui import TerminalUI
    ui = TerminalUI(assistant_mgr, shutdown_event=shutdown_event, pipeline=pipeline)
    ui._console_loop()


def main() -> None:
    _install_exception_hooks()
    
    pid = os.getpid()
    parent_pid = os.getppid() if hasattr(os, "getppid") else 0
    logger.info(f"[PROCESS] PID={pid} PARENT_PID={parent_pid}")
    logger.info(f"[MAIN] PID={pid}")
    logger.info(f"[MAIN] THREAD={threading.current_thread().name}")
    if "--setup-local-conversation-model" in sys.argv:
        from services.voice.local_conversation_runtime import get_local_conversation_runtime
        runtime = get_local_conversation_runtime()
        success = runtime.setup_model()
        sys.exit(0 if success else 1)

    if "--conversation-model-smoke-test" in sys.argv:
        from services.voice.local_conversation_runtime import get_local_conversation_runtime
        runtime = get_local_conversation_runtime()
        out = runtime.smoke_test()
        print(out)
        sys.exit(0)

    logger.info("Initializing Sam (Service Architecture)...")

    shutdown_event = threading.Event()

    # 1. Import Canonical Core Manager from services
    from services.assistant_manager import assistant
    assistant.shutdown_event = shutdown_event

    # 2. Start core services immediately on application launch
    assistant.start()

    try:
        # 3. Check for headless mode flag / environment
        is_headless = "--headless" in sys.argv or os.getenv("HEADLESS", "false").lower() == "true"

        if not is_headless:
            # 4. Canonical Desktop GUI Control Center
            logger.info("[MAIN] LAUNCHING_DESKTOP_GUI")
            from PySide6.QtWidgets import QApplication
            from PySide6.QtCore import QTimer
            from ui.window import SamMainWindow

            app = QApplication.instance() or QApplication(sys.argv)
            app.setApplicationName("Sam AI Assistant")
            window = SamMainWindow(assistant, shutdown_event=shutdown_event)
            window.show()

            # Keep Python signal processing alive for Ctrl+C via Qt timer tick
            signal_timer = QTimer()
            signal_timer.timeout.connect(lambda: None)
            signal_timer.start(500)

            logger.info("[MAIN] ENTERING_QT_EVENT_LOOP")
            logger.info(
                "[STARTUP] FULLY_READY\n"
                "core=true\n"
                "ui=true"
            )
            logger.info("[Main] Sam Desktop Control Center is active and running. Close window or press Ctrl+C to terminate.")

            try:
                app.exec()
            except KeyboardInterrupt:
                logger.info("[MAIN] SHUTDOWN_REQUESTED reason=\"keyboard_interrupt\" via Ctrl+C.")
                shutdown_event.set()
            finally:
                shutdown_event.set()
        else:
            # Fallback headless loop
            logger.info("[MAIN] ENTERING_RUNTIME_LOOP (HEADLESS)")
            logger.info(
                "[STARTUP] FULLY_READY\n"
                "core=true\n"
                "ui=false\n"
                "headless=true"
            )
            logger.info("[Main] Sam assistant headless runtime active. Press Ctrl+C to terminate.")
            try:
                while not shutdown_event.is_set():
                    shutdown_event.wait(timeout=1.0)
            except KeyboardInterrupt:
                logger.info("[MAIN] SHUTDOWN_REQUESTED reason=\"keyboard_interrupt\" via Ctrl+C.")
                shutdown_event.set()
            except Exception as e:
                logger.error(f"[MAIN] Unhandled error in main loop: {e}", exc_info=True)
                shutdown_event.set()
    except Exception as e:
        logger.error(f"[MAIN] Fatal error in main application loop: {e}", exc_info=True)
        shutdown_event.set()
    finally:
        logger.info("[MAIN] RUNTIME_LOOP_EXIT reason=\"shutdown_event_set\"")
        logger.info("[MAIN] SHUTDOWN_REQUESTED reason=\"system_shutdown\"")
        logger.info("[SAM_SHUTDOWN] STEP=1_STOP_ACCEPTING_COMMANDS")
        logger.info("[SAM_SHUTDOWN] STEP=2_STOP_WAKE_DETECTION")
        logger.info("[SAM_SHUTDOWN] STEP=3_STOP_MICROPHONE")
        try:
            from pipelines.voice.speech_input_runtime import get_speech_input_runtime
            get_speech_input_runtime().shutdown()
        except Exception:
            pass

        logger.info("[SAM_SHUTDOWN] STEP=4_FINISH_STOP_TTS")
        try:
            from pipelines.voice.tts_runtime import get_tts_runtime
            get_tts_runtime().shutdown()
        except Exception:
            pass

        logger.info("[SAM_SHUTDOWN] STEP=5_DRAIN_CLOSE_SPEAKER")
        try:
            from services.audio.audio_runtime import get_audio_runtime
            get_audio_runtime().shutdown()
        except Exception:
            pass

        logger.info("[SAM_SHUTDOWN] STEP=6_STOP_WORKER_THREADS")
        logger.info("[SAM_SHUTDOWN] STEP=7_STOP_ASSISTANT_SERVICES")
        try:
            assistant.stop()
        except Exception as stop_err:
            logger.warning(f"[Main] Error stopping assistant services: {stop_err}")

        logger.info("[SAM_SHUTDOWN] STEP=8_CLOSE_APPLICATION")
        logger.info("[MAIN] SAM_SHUTDOWN_COMPLETE")
        logger.info("[PROCESS] EXIT_CODE=0")
        logger.info("[MAIN] RETURNING reason=\"clean_shutdown\"")
        logger.info("[MAIN] MAIN_FUNCTION_EXIT")
        sys.exit(0)


if __name__ == "__main__":
    main()