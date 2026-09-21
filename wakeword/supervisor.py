"""
Wake word thread supervisor.

Monitors the wake word detection loop thread on a heartbeat.
Automatically restarts the thread on failure or unexpected death
with exponential backoff and degraded state management.
"""

import threading
import time
from typing import Callable, Optional

from logs.logger import logger

class WakeWordSupervisor:
    """Monitors and recovers the wake word detection thread."""

    def __init__(self, target: Callable[[], None], name: str = "AssistantLoopThread", heartbeat: float = 5.0) -> None:
        self._target = target
        self._name = name
        self._heartbeat = heartbeat
        self._thread: Optional[threading.Thread] = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._running = False
        
        # Health & Recovery metrics
        self.crash_count = 0
        self.status = "STOPPED"  # STOPPED, RUNNING, RECOVERING, DEGRADED
        self.start_time = 0.0
        self.last_crash_reason: Optional[str] = None
        self.consecutive_crashes = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        """Starts the supervised wake word detection thread and the supervisor."""
        with self._lock:
            if self._running:
                logger.warning("[Supervisor] Supervisor is already running.")
                return
            
            logger.info("[Supervisor] Starting wake word supervisor...")
            self._running = True
            self.start_time = time.time()
            self.status = "RUNNING"
            self.consecutive_crashes = 0
            
            self._start_thread()
            
            self._monitor_thread = threading.Thread(
                target=self._monitor_loop,
                daemon=True,
                name="WakeWordSupervisorMonitor"
            )
            self._monitor_thread.start()
            logger.info("[Supervisor] Supervisor started successfully.")

    def stop(self) -> None:
        """Stops the supervisor and worker thread."""
        with self._lock:
            if not self._running:
                return
            logger.info("[Supervisor] Stopping wake word supervisor...")
            self._running = False
            self.status = "STOPPED"
            # Note: We rely on the worker target thread check loop or stop_condition to exit.

    def _start_thread(self) -> None:
        """Initializes and starts the managed loop thread."""
        self._thread = threading.Thread(
            target=self._target_wrapper,
            daemon=True,
            name=self._name
        )
        self._thread.start()
        logger.info(f"[SUPERVISOR] Worker started: name='{self._name}'")
        logger.info(f"[Supervisor] Managed thread '{self._name}' started.")

    def _target_wrapper(self) -> None:
        """Wraps the target function to catch and record exceptions."""
        try:
            self._target()
        except Exception as e:
            logger.error(
                f"[WORKER_FATAL]\n"
                f"name=\"{self._name}\"\n"
                f"exception=\"{e}\"\n"
                f"restartable=true"
            )
            logger.error(f"[SUPERVISOR] Worker crashed: name='{self._name}' error={e}", exc_info=True)
            logger.error(f"[Supervisor] Managed thread '{self._name}' crashed: {e}", exc_info=True)
            with self._lock:
                self.last_crash_reason = str(e)
            raise
        finally:
            logger.info(f"[SUPERVISOR] Worker stopped: name='{self._name}'")

    def _monitor_loop(self) -> None:
        """Heartbeat monitor loop."""
        backoff = 1.0
        while True:
            time.sleep(self._heartbeat)
            
            with self._lock:
                if not self._running:
                    logger.info("[Supervisor] Supervisor stopped. Exiting monitor loop.")
                    break
                
                # Check if the managed thread is still alive
                if self._thread is None or not self._thread.is_alive():
                    self.crash_count += 1
                    self.consecutive_crashes += 1
                    
                    if not self.last_crash_reason:
                        self.last_crash_reason = "Thread exited unexpectedly without exception."
                        
                    logger.warning(
                        f"[Supervisor] Managed thread '{self._name}' is dead! "
                        f"Crash count: {self.crash_count}, consecutive: {self.consecutive_crashes}, "
                        f"Reason: {self.last_crash_reason}"
                    )
                    
                    if self.consecutive_crashes >= 5:
                        self.status = "DEGRADED"
                        logger.error("[Supervisor] Maximum consecutive crashes reached. Supervisor entering DEGRADED state.")
                        continue
                    
                    self.status = "RECOVERING"
                    
                    # Exponential backoff (1s, 2s, 4s, ..., max 30s)
                    sleep_time = min(backoff, 30.0)
                    logger.info(f"[Supervisor] Waiting {sleep_time}s before restarting thread...")
                    
                    # Release lock during backoff sleep to avoid blocking get_health
                    self._lock.release()
                    try:
                        time.sleep(sleep_time)
                    finally:
                        self._lock.acquire()
                    
                    # Check if we were stopped during sleep
                    if not self._running:
                        break
                    
                    backoff *= 2.0
                    
                    logger.info("[Supervisor] Restarting managed thread...")
                    logger.info(f"[SUPERVISOR] Worker restarted: name='{self._name}'")
                    try:
                        self._start_thread()
                        self.status = "RUNNING"
                    except Exception as err:
                        logger.error(f"[Supervisor] Failed to restart thread: {err}")
                        self.last_crash_reason = f"Restart failed: {err}"
                else:
                    # Thread is healthy
                    self.consecutive_crashes = 0
                    backoff = 1.0
                    self.status = "RUNNING"

    def get_health(self) -> dict:
        """Returns structured health status."""
        with self._lock:
            uptime = time.time() - self.start_time if (self.start_time > 0 and self._running) else 0.0
            return {
                "status": self.status,
                "crash_count": self.crash_count,
                "consecutive_crashes": self.consecutive_crashes,
                "uptime_sec": round(uptime, 1),
                "last_crash_reason": self.last_crash_reason
            }
