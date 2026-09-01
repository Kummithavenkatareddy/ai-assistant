import queue
import threading
import time
from typing import Optional
from logs.logger import logger

try:
    import pythoncom
    import win32com.client
    HAS_WIN32COM = True
except ImportError:
    HAS_WIN32COM = False
    pythoncom = None
    win32com = None

SVSFPurgeBeforeSpeak = 2
SVSFDefault = 0


class TTSWorkerThread(threading.Thread):
    """
    Dedicated, persistent worker thread for SAPI.SpVoice TTS.
    Calls pythoncom.CoInitialize() inside run() before entering the loop,
    instantiates win32com.client.Dispatch("SAPI.SpVoice") once,
    maintains a thread-safe queue of speech tasks (text, completed_event, interrupt),
    and handles interruption (SVSFPurgeBeforeSpeak = 2) and COM exceptions gracefully.
    """

    def __init__(self, task_queue: queue.Queue):
        super().__init__(name="TTSWorkerThread", daemon=True)
        self.queue = task_queue
        self.speaker = None
        self.is_speaking = False
        self._running = True

    def stop(self) -> None:
        self._running = False

    def _init_sapi(self) -> bool:
        """Initializes COM and SAPI.SpVoice once per thread/re-init cycle."""
        try:
            if pythoncom:
                pythoncom.CoInitialize()
            if win32com and win32com.client:
                self.speaker = win32com.client.Dispatch("SAPI.SpVoice")
                logger.info("[TTSWorkerThread] SAPI.SpVoice initialized successfully.")
                return True
        except Exception as exc:
            logger.error(f"[TTSWorkerThread] Failed to initialize SAPI.SpVoice: {exc}")
            self.speaker = None
        return False

    def _reinit_sapi(self) -> None:
        """Gracefully re-initializes COM and SAPI after an unhandled exception."""
        logger.warning("[TTSWorkerThread] Re-initializing COM/SAPI after exception...")
        try:
            if self.speaker:
                self.speaker = None
            if pythoncom:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
        except Exception as exc:
            logger.warning(f"[TTSWorkerThread] Error during COM cleanup: {exc}")
        
        time.sleep(0.1)
        self._init_sapi()

    def run(self) -> None:
        """Worker thread main loop."""
        logger.info("[TTSWorkerThread] Persistent worker thread started.")
        self._init_sapi()

        while self._running:
            try:
                try:
                    item = self.queue.get(timeout=0.2)
                except queue.Empty:
                    continue

                if item is None:
                    self.queue.task_done()
                    break

                # Unpack task item: tuple of (text, completed_event, interrupt)
                completed_event = None
                if isinstance(item, tuple):
                    if len(item) == 2:
                        text, interrupt = item
                    elif len(item) == 3:
                        text, completed_event, interrupt = item
                    else:
                        text, interrupt = str(item[0]), False
                else:
                    text, interrupt = str(item), False

                if interrupt:
                    logger.info("[TTSWorkerThread] Interruption requested. Purging speech queue.")
                    if self.speaker:
                        try:
                            self.speaker.Speak("", SVSFPurgeBeforeSpeak)
                        except Exception as purge_exc:
                            logger.warning(f"[TTSWorkerThread] Purge exception: {purge_exc}")
                    
                    # Drain remaining items in queue
                    while not self.queue.empty():
                        try:
                            drained = self.queue.get_nowait()
                            if isinstance(drained, tuple) and len(drained) >= 2 and hasattr(drained[1], "set"):
                                if drained[1]:
                                    drained[1].set()
                            self.queue.task_done()
                        except queue.Empty:
                            break

                    if completed_event:
                        completed_event.set()
                    self.queue.task_done()
                    continue

                if not text or not text.strip():
                    if completed_event:
                        completed_event.set()
                    self.queue.task_done()
                    continue

                self.is_speaking = True
                try:
                    logger.info(f"[TTSWorkerThread] Speaking: '{text[:50]}...'")
                    if self.speaker:
                        self.speaker.Speak(text, SVSFDefault)
                    else:
                        # Simulated delay if SAPI is missing
                        time.sleep(min(len(text) * 0.02, 0.5))
                except Exception as com_exc:
                    logger.error(f"[TTSWorkerThread] Exception during Speak execution: {com_exc}")
                    self._reinit_sapi()
                finally:
                    self.is_speaking = False
                    self.last_speech_end_time = time.time()
                    if completed_event:
                        completed_event.set()
                    self.queue.task_done()

            except Exception as loop_exc:
                logger.error(f"[TTSWorkerThread] Unhandled loop exception: {loop_exc}", exc_info=True)
                self._reinit_sapi()

        # Thread exit cleanup
        try:
            if pythoncom:
                pythoncom.CoUninitialize()
        except Exception:
            pass
        logger.info("[TTSWorkerThread] Thread terminated cleanly.")


class TTSService:
    """
    Singleton TTS Service maintaining a persistent TTSWorkerThread
    and providing thread-safe speech execution and interruption APIs.
    """

    def __init__(self):
        self.task_queue = queue.Queue()
        self.worker = TTSWorkerThread(self.task_queue)
        self.worker.last_speech_end_time = 0.0
        self.worker.start()

    def speak(self, text: str, completed_event: Optional[threading.Event] = None, interrupt: bool = False) -> None:
        """Enqueue a speech task."""
        self.task_queue.put((text, completed_event, interrupt))

    def interrupt(self) -> None:
        """Interrupt active speech immediately and flush remaining queue."""
        logger.info("[TTSService] Interruption requested.")
        if self.worker and self.worker.speaker:
            try:
                self.worker.speaker.Speak("", SVSFPurgeBeforeSpeak)
            except Exception as exc:
                logger.warning(f"[TTSService] Speaker purge failed: {exc}")
        
        # Drain remaining tasks in queue
        while not self.task_queue.empty():
            try:
                item = self.task_queue.get_nowait()
                if isinstance(item, tuple) and len(item) >= 2 and hasattr(item[1], "set") and item[1]:
                    item[1].set()
                self.task_queue.task_done()
            except queue.Empty:
                break

    def is_speaking_or_queued(self) -> bool:
        """Returns True if worker is speaking or tasks remain in queue."""
        return self.worker.is_speaking or not self.task_queue.empty()

    def is_speaking_or_cooldown(self, cooldown_sec: float = 0.3) -> bool:
        """Returns True if worker is speaking, tasks remain in queue, or 300ms post-TTS cooldown has not elapsed."""
        if self.is_speaking_or_queued():
            return True
        return (time.time() - getattr(self.worker, "last_speech_end_time", 0.0)) < cooldown_sec

    def stop(self) -> None:
        """Stop worker thread gracefully."""
        self.worker.stop()
        self.task_queue.put(None)


_tts_service_instance: Optional[TTSService] = None

def get_tts_service() -> TTSService:
    global _tts_service_instance
    if _tts_service_instance is None or not _tts_service_instance.worker.is_alive():
        _tts_service_instance = TTSService()
    return _tts_service_instance
