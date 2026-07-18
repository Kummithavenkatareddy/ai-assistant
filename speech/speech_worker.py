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
        self.is_speaking = False
        self.last_tts_duration_sec = 0.0
        self.worker_thread = threading.Thread(target=self._run, daemon=True, name="SpeechWorkerThread")
        self.worker_thread.start()

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """Enqueue speech request."""
        self.queue.put((text, completed_event))

    def is_speaking_or_queued(self) -> bool:
        """Checks if speech worker is active or has queued playbacks."""
        return self.is_speaking or not self.queue.empty()

    def interrupt(self) -> None:
        """Interrupt current speech playback immediately and clear remaining queue."""
        logger.info("[SpeechWorker] Interruption triggered. Clearing speech queue...")
        self.interrupt_event.set()
        # Drain the queue with a bounded loop to prevent TOCTOU races
        # between queue.empty() and queue.get_nowait()
        drained = 0
        max_drain = 100  # Safety bound
        while drained < max_drain:
            try:
                item = self.queue.get_nowait()
                if isinstance(item, tuple) and len(item) > 1 and item[1]:
                    item[1].set()
                self.queue.task_done()
                drained += 1
            except queue.Empty:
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
        engine = None
        try:
            engine = pyttsx3.init()
            engine.setProperty('rate', 170)
        except Exception as exc:
            logger.error(f"[SpeechWorker] Failed to initialize pyttsx3: {exc}")

        if engine is None:
            logger.warning("[SpeechWorker] TTS engine not initialized. Running in fallback mode.")
            while True:
                try:
                    item = self.queue.get()
                    if not item:
                        self.queue.task_done()
                        continue
                    if isinstance(item, tuple):
                        text, completed_event = item
                    else:
                        text, completed_event = item, None
                    if completed_event:
                        completed_event.set()
                    self.queue.task_done()
                except Exception as e:
                    logger.error(f"[SpeechWorker] Error in fallback worker loop: {e}")
                    time.sleep(0.5)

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
                item = self.queue.get()
                if not item:
                    self.queue.task_done()
                    continue
                
                if isinstance(item, tuple):
                    text, completed_event = item
                else:
                    text, completed_event = item, None
                
                # Check if it was interrupted while waiting in the queue
                if self.interrupt_event.is_set():
                    if completed_event:
                        completed_event.set()
                    self.queue.task_done()
                    continue
                
                if text:
                    emit_event("SPEAKING", {"text": text})
                    logger.info("[SESSION] Speaking")
                    logger.info(f"[SpeechWorker] Speaking: '{text}'")
                    
                    self.is_speaking = True
                    try:
                        logger.info("[Timing] TTS started")
                        tts_start = time.time()
                        with self.engine_lock:
                            engine.say(text)
                            engine.runAndWait()
                        tts_dur = time.time() - tts_start
                        self.last_tts_duration_sec = tts_dur
                        logger.info(f"[Timing] TTS / Audio playback completed: {tts_dur:.2f} sec")
                    except Exception as e:
                        logger.exception("[TTS] Failed to generate/play speech")
                    finally:
                        self.is_speaking = False
                
                if completed_event:
                    completed_event.set()
                    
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
