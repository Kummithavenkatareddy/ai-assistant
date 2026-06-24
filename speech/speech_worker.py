import queue
import threading
import time
import pyttsx3
from typing import Optional
from logs.logger import logger
from ws.events import emit_event

class SpeechWorker:
    """Thread-safe non-blocking speech worker managing a queue of TTS playbacks."""
    
    def __init__(self):
        self.queue = queue.Queue()
        self.interrupt_event = threading.Event()
        self.engine_lock = threading.Lock()
        self.worker_thread = threading.Thread(target=self._run, daemon=True, name="SpeechWorkerThread")
        self.worker_thread.start()

    def speak(self, text: str) -> None:
        """Enqueue speech request."""
        self.queue.put(text)

    def interrupt(self) -> None:
        """Interrupt current speech playback immediately and clear remaining queue."""
        logger.info("[SpeechWorker] Interruption triggered. Clearing speech queue...")
        self.interrupt_event.set()
        # Drain the queue
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except (queue.Empty, ValueError):
                break

    def cancel(self) -> None:
        """Cancel current speech."""
        self.interrupt()

    def replace(self, text: str) -> None:
        """Interrupt and clear queue, then speak new text immediately."""
        self.interrupt()
        # Brief pause to let worker thread stop and clear states
        time.sleep(0.1)
        self.speak(text)

    def _run(self) -> None:
        """Main worker loop."""
        logger.info("[SpeechWorker] Background thread started.")
        # Initialize pyttsx3 in this worker thread so it matches the calling thread context
        try:
            engine = pyttsx3.init()
            engine.setProperty('rate', 170)
        except Exception as exc:
            logger.error(f"[SpeechWorker] Failed to initialize pyttsx3: {exc}")
            return

        def on_word(name, location, length):
            if self.interrupt_event.is_set():
                logger.info("[SpeechWorker] Stop event detected. Aborting active speech.")
                engine.stop()

        try:
            engine.connect('word', on_word)
        except Exception as exc:
            logger.warning(f"[SpeechWorker] Failed to connect word callback: {exc}")

        while True:
            try:
                self.interrupt_event.clear()
                text = self.queue.get()
                if not text:
                    self.queue.task_done()
                    continue
                
                # Check if it was interrupted while waiting in the queue
                if self.interrupt_event.is_set():
                    self.queue.task_done()
                    continue
                
                emit_event("SPEAKING", {"text": text})
                logger.info(f"[SpeechWorker] Speaking: '{text}'")
                
                with self.engine_lock:
                    engine.say(text)
                    engine.runAndWait()
                    
                self.queue.task_done()
                
                # If we were not interrupted, transition back to IDLE
                if not self.interrupt_event.is_set():
                    emit_event("IDLE")
            except Exception as exc:
                logger.error(f"[SpeechWorker] Error in worker loop: {exc}")
                time.sleep(1.0)


_worker: Optional[SpeechWorker] = None

def get_speech_worker() -> SpeechWorker:
    global _worker
    if _worker is None:
        _worker = SpeechWorker()
    return _worker
