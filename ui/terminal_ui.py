"""
Canonical Terminal UI for Sam AI Assistant.

Provides an interactive console interface supporting commands ('help', 'status', 'open youtube', 'exit')
and unified input pipeline command submission. Decoupled from process lifetime.
"""

import sys
import time
import threading
from typing import Optional, Any
from logs.logger import logger
from core.event_bus import get_event_bus
from core.events import get_system_state


class TerminalUI:
    """
    Canonical interactive console UI for Sam.
    Owns interactive stdin reading with 'Sam > ' prompt.
    """

    BANNER = (
        "\n============================================================\n"
        "Sam AI Assistant — Interactive Terminal Console\n"
        "Type a command (e.g. 'help', 'status', 'open youtube', or 'exit')\n"
        "============================================================\n"
    )

    def __init__(
        self,
        assistant_manager: Any,
        shutdown_event: Optional[threading.Event] = None,
        pipeline: Optional[Any] = None
    ) -> None:
        self.assistant = assistant_manager
        self.shutdown_event = shutdown_event or getattr(assistant_manager, "shutdown_event", None) or threading.Event()
        self.pipeline = pipeline
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._is_interactive = False

        # Subscribe to EventBus for state or workflow updates
        try:
            get_event_bus().subscribe("state:*", self._on_state_event)
            get_event_bus().subscribe("workflow_event", self._on_workflow_event)
        except Exception:
            pass

    def _on_state_event(self, event_type: str, data: Any) -> None:
        pass

    def _on_workflow_event(self, event_type: str, data: Any) -> None:
        pass

    def is_interactive(self) -> bool:
        """Returns True if stdin is an interactive TTY."""
        try:
            return bool(sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty())
        except Exception:
            return False

    def start(self) -> None:
        """Starts the terminal console thread."""
        if self._thread is not None and self._thread.is_alive():
            logger.warning("[UI] TerminalUI thread already running.")
            return

        self._running = True
        self._thread = threading.Thread(
            target=self._console_loop,
            daemon=True,
            name="TerminalConsoleThread"
        )
        self._thread.start()

    def stop(self) -> None:
        """Stops the terminal console loop."""
        self._running = False

    def _console_loop(self) -> None:
        """Interactive console reading loop."""
        self._running = True
        logger.info("[THREAD] START name=TerminalConsoleThread daemon=True")
        logger.info("[UI] Terminal UI starting")

        try:
            if sys.stdin is None or getattr(sys.stdin, "closed", False) is True:
                logger.info("[UI] TERMINAL_UNAVAILABLE reason=\"stdin unavailable\"")
                logger.info("[TERMINAL] STDIN_UNAVAILABLE")
                return

            self._is_interactive = self.is_interactive()
            logger.info("[UI] Terminal UI started. Interactive console loop active.")
            print(self.BANNER, flush=True)

            if self.pipeline is not None:
                pipeline = self.pipeline
            else:
                from core.unified_input_pipeline import get_unified_pipeline
                pipeline = get_unified_pipeline()

            while self._running and not self.shutdown_event.is_set():
                try:
                    cmd = input("Sam > ").strip().lstrip("\ufeff")
                    if not cmd:
                        continue

                    lower_cmd = cmd.lower()
                    if lower_cmd in ("exit", "quit", "q"):
                        logger.info("[MAIN] SHUTDOWN_REQUESTED reason=\"user_exit\" via terminal command.")
                        print("\nStopping Sam assistant...")
                        self.shutdown_event.set()
                        break
                    elif lower_cmd == "help":
                        print("\nAvailable Commands:")
                        print("  help          - Display this help message")
                        print("  status        - Show runtime and audio subsystem status")
                        print("  open youtube  - Example desktop/browser automation command")
                        print("  exit          - Stop and exit Sam assistant")
                        print("  <text>        - Ingest user command via unified input pipeline\n")
                    elif lower_cmd == "status":
                        self._print_status()
                    else:
                        req_id = pipeline.submit(source="TEXT", text=cmd)
                        print(f"[Accepted] request_id={req_id} text=\"{cmd}\"")
                except EOFError:
                    logger.info("[TERMINAL] EOF_RECEIVED")
                    logger.info("[UI] TERMINAL_UNAVAILABLE reason=\"stdin EOF\"")
                    # Do NOT terminate Sam on EOF — keep assistant running
                    break
                except (KeyboardInterrupt, OSError) as term_err:
                    logger.info(f"[TERMINAL] Console interrupted: {term_err}")
                    break
                except Exception as exc:
                    logger.error(f"[TERMINAL] Unexpected error in console loop: {exc}")
                    time.sleep(0.5)
        finally:
            logger.info("[THREAD] STOP name=TerminalConsoleThread")

    def _print_status(self) -> None:
        """Prints live subsystem status report to console."""
        from speech.audio_utils import AudioDeviceManager
        try:
            dev = AudioDeviceManager.get_input_device(caller="TerminalConsole.status", purpose="status_query")
            mic_info = f"{dev.name} (API: {dev.hostapi}, Idx: {dev.device_index}, Rate: {dev.samplerate}Hz)"
        except Exception:
            mic_info = "Unknown"

        ww_info = "Not running"
        if self.assistant and getattr(self.assistant, "wake_word", None):
            try:
                health = self.assistant.wake_word.detector.health_check() if self.assistant.wake_word.detector else {}
                ww_info = f"{health.get('detector', 'OpenWakeWord')} ({health.get('status', 'ACTIVE')})"
            except Exception:
                ww_info = "ACTIVE"

        print(f"\n[Status] System State: {get_system_state()} | Audio Mic: {mic_info} | Wake Detector: {ww_info}\n")


def start_ui(assistant_manager, shutdown_event: Optional[threading.Event] = None) -> TerminalUI:
    """Convenience helper to start TerminalUI."""
    ui = TerminalUI(assistant_manager, shutdown_event=shutdown_event)
    ui.start()
    return ui


# Export canonical desktop window alias for test and backward compatibility
from ui.sam_control_center import SamMainWindow
samTerminalWindow = SamMainWindow
