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


def main() -> None:
    _install_exception_hooks()
    
    pid = os.getpid()
    parent_pid = os.getppid() if hasattr(os, "getppid") else 0
    logger.info(f"[PROCESS] PID={pid} PARENT_PID={parent_pid}")
    logger.info(f"[MAIN] PID={pid}")
    logger.info(f"[MAIN] THREAD={threading.current_thread().name}")
    from persistence.task_state_store import get_canonical_database_path
    from logs.logger import get_canonical_log_dir
    logger.info(
        f"[ENVIRONMENT] SAM_DATA_DIR={os.environ.get('SAM_DATA_DIR', '(repo)')} "
        f"SAM_LOG_DIR={get_canonical_log_dir()} "
        f"DATABASE={get_canonical_database_path()}"
    )
    if "--setup-local-conversation-model" in sys.argv:
        from interaction.voice.local_conversation_runtime import get_local_conversation_runtime
        runtime = get_local_conversation_runtime()
        success = runtime.setup_model()
        sys.exit(0 if success else 1)

    if "--conversation-model-smoke-test" in sys.argv:
        from interaction.voice.local_conversation_runtime import get_local_conversation_runtime
        runtime = get_local_conversation_runtime()
        out = runtime.smoke_test()
        print(out)
        sys.exit(0)

    logger.info("Initializing Sam (Service Architecture)...")

    shutdown_event = threading.Event()

    # 1. Import Canonical Core Manager from services
    from services.assistant_manager import assistant
    assistant.shutdown_event = shutdown_event

    # 2. Start desktop integration API server (FastAPI REST + WebSocket)
    # SAM runs as a headless backend service powering the Tauri 2 desktop application.
    server_instance = None
    exit_code = 0
    core_start_attempted = False
    try:
        if "--no-server" not in sys.argv:
            from server.lifecycle import start_server_in_thread, stop_server
            port = 8765
            host = "127.0.0.1"
            token = os.getenv("SAM_AUTH_TOKEN")
            for i, arg in enumerate(sys.argv):
                if arg == "--port" and i + 1 < len(sys.argv):
                    try:
                        port = int(sys.argv[i + 1])
                    except ValueError:
                        pass
                elif arg == "--host" and i + 1 < len(sys.argv):
                    host = sys.argv[i + 1]
                elif arg == "--token" and i + 1 < len(sys.argv):
                    token = sys.argv[i + 1]

            logger.info(f"[MAIN] Starting Tauri backend desktop API server on http://{host}:{port}")
            server_instance = start_server_in_thread(host=host, port=port, token=token)

        # 3. Start core services immediately on application launch
        core_start_attempted = True
        assistant.start()

        logger.info("[MAIN] ENTERING_RUNTIME_LOOP (HEADLESS_TAURI_BACKEND)")
        logger.info(
            "[STARTUP] FULLY_READY\n"
            "core=true\n"
            "desktop_frontend=tauri\n"
            "pyside_gui=removed\n"
            "terminal_ui=removed\n"
            "headless_backend=true"
        )
        logger.info("[Main] SAM backend service active (Tauri desktop integration). Press Ctrl+C to terminate.")

        while not shutdown_event.is_set():
            if server_instance is not None and server_instance.should_exit:
                raise RuntimeError("Desktop API stopped while the assistant was running")
            shutdown_event.wait(timeout=1.0)
    except KeyboardInterrupt:
        logger.info("[MAIN] SHUTDOWN_REQUESTED reason=\"keyboard_interrupt\" via Ctrl+C.")
        shutdown_event.set()
    except Exception as e:
        exit_code = 1
        logger.error(f"[MAIN] Startup/runtime failed: {e}", exc_info=True)
        shutdown_event.set()
    finally:
        logger.info("[MAIN] RUNTIME_LOOP_EXIT reason=\"shutdown_event_set\"")
        logger.info("[MAIN] SHUTDOWN_REQUESTED reason=\"system_shutdown\"")
        if server_instance:
            try:
                from server.lifecycle import stop_server
                stop_server()
            except Exception:
                pass
        if core_start_attempted:
            logger.info("[SAM_SHUTDOWN] STEP=1_STOP_ACCEPTING_COMMANDS")
            logger.info("[SAM_SHUTDOWN] STEP=2_STOP_WAKE_DETECTION")
            logger.info("[SAM_SHUTDOWN] STEP=3_STOP_MICROPHONE")
            try:
                from interaction.voice.speech_input import get_speech_input_runtime
                get_speech_input_runtime().shutdown()
            except Exception:
                pass

            logger.info("[SAM_SHUTDOWN] STEP=4_FINISH_STOP_TTS")
            try:
                from interaction.voice.tts import get_tts_runtime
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
            try:
                from memory.episodic_memory import shutdown_episodic_background  # noqa: PLC0415
                shutdown_episodic_background(timeout_sec=2.5)
            except Exception as bg_err:
                logger.warning(f"[Main] Error stopping episodic background workers: {bg_err}")

            logger.info("[SAM_SHUTDOWN] STEP=7_STOP_ASSISTANT_SERVICES")
            try:
                assistant.stop()
            except Exception as stop_err:
                logger.warning(f"[Main] Error stopping assistant services: {stop_err}")

        logger.info("[SAM_SHUTDOWN] STEP=8_CLOSE_APPLICATION")
        logger.info("[MAIN] SAM_SHUTDOWN_COMPLETE")
        logger.info(f"[PROCESS] EXIT_CODE={exit_code}")
        logger.info("[MAIN] RETURNING reason=%s", "failure" if exit_code else "clean_shutdown")
        logger.info("[MAIN] MAIN_FUNCTION_EXIT")
        sys.exit(exit_code)


if __name__ == "__main__":
    main()