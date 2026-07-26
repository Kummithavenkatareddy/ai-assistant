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
        logger.info(f"[SpeechWorker][Telemetry] Init. Worker thread created: name={self.worker_thread.name}")
        self.worker_thread.start()

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """Enqueue speech request."""
        caller_thread = threading.current_thread()
        logger.info(
            f"[SpeechWorker][Telemetry] speak called: caller_thread={caller_thread.name} (id={caller_thread.ident}), "
            f"text_length={len(text or '')}, queue_size_before={self.queue.qsize()}"
        )
        self.queue.put((text, completed_event))
        logger.info(f"[SpeechWorker][Telemetry] speak enqueued successfully. queue_size_after={self.queue.qsize()}")

    def is_speaking_or_queued(self) -> bool:
        """Checks if speech worker is active or has queued playbacks."""
        active = self.is_speaking or not self.queue.empty()
        logger.debug(f"[SpeechWorker][Telemetry] is_speaking_or_queued checked: result={active} (is_speaking={self.is_speaking}, queue_empty={self.queue.empty()})")
        return active

    def interrupt(self) -> None:
        """Interrupt current speech playback immediately and clear remaining queue."""
        caller_thread = threading.current_thread()
        logger.info(
            f"[SpeechWorker][Telemetry] Interruption triggered: caller_thread={caller_thread.name} (id={caller_thread.ident}), "
            f"queue_size_before={self.queue.qsize()}"
        )
        self.interrupt_event.set()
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
        logger.info(f"[SpeechWorker][Telemetry] Interrupted. Drained {drained} items. queue_size_after={self.queue.qsize()}")

    def cancel(self) -> None:
        """Cancel current speech."""
        logger.info("[SpeechWorker][Telemetry] cancel called")
        self.interrupt()

    def replace(self, text: str) -> None:
        """Interrupt and clear queue, then speak new text immediately."""
        logger.info(f"[SpeechWorker][Telemetry] replace called with text: '{text}'")
        self.interrupt()
        time.sleep(0.1)
        self.speak(text)

    def _run(self) -> None:
        """Main worker loop."""
        worker_ident = threading.get_ident()
        logger.info(f"[SpeechWorker][Telemetry] Background thread started: ident={worker_ident}")
        
        engine = None
        try:
            logger.info("[SpeechWorker][Telemetry] Initializing pyttsx3 engine...")
            engine = pyttsx3.init()
            engine.setProperty('rate', 170)
            logger.info("[SpeechWorker][Telemetry] pyttsx3 engine initialized successfully.")
        except Exception as exc:
            logger.error(f"[SpeechWorker][Telemetry] Failed to initialize pyttsx3: {exc}", exc_info=True)

        if engine is None:
            logger.warning("[SpeechWorker][Telemetry] TTS engine not initialized. Running in fallback mode.")
            while True:
                try:
                    item = self.queue.get()
                    logger.info(f"[SpeechWorker][Telemetry] Fallback queue item popped: {item}")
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
                    logger.error(f"[SpeechWorker][Telemetry] Error in fallback worker loop: {e}", exc_info=True)
                    time.sleep(0.5)

        # Connect SAPI callbacks with telemetry
        def on_start(name):
            logger.info(f"[SpeechWorker][Telemetry] Callback: 'start-utterance' triggered for name: {name}")

        def on_end(name, completed):
            logger.info(f"[SpeechWorker][Telemetry] Callback: 'end-utterance' triggered for name: {name}, completed={completed}")

        def on_word(name, location, length):
            logger.debug(f"[SpeechWorker][Telemetry] Callback: 'word' triggered at location={location}, length={length}")
            if self.interrupt_event.is_set():
                logger.info("[SpeechWorker][Telemetry] Stop event detected in word callback. Aborting active speech.")
                try:
                    engine.stop()
                    logger.info("[SpeechWorker][Telemetry] pyttsx3 engine.stop() called successfully.")
                except Exception as e:
                    logger.error(f"[SpeechWorker][Telemetry] Error calling engine.stop(): {e}", exc_info=True)

        def on_error(name, exception):
            logger.error(f"[SpeechWorker][Telemetry] Callback: 'error' triggered for name: {name}, exception: {exception}")

        try:
            engine.connect('started-utterance', on_start)
            engine.connect('finished-utterance', on_end)
            engine.connect('word', on_word)
            engine.connect('error', on_error)
            logger.info("[SpeechWorker][Telemetry] All engine callbacks connected.")
        except Exception as exc:
            logger.warning(f"[SpeechWorker][Telemetry] Failed to connect callbacks: {exc}", exc_info=True)

        while True:
            try:
                self.interrupt_event.clear()
                logger.info("[SpeechWorker][Telemetry] Waiting for next item in queue...")
                item = self.queue.get()
                logger.info(f"[SpeechWorker][Telemetry] Popped item from queue: {item}")
                if not item:
                    self.queue.task_done()
                    continue
                
                if isinstance(item, tuple):
                    text, completed_event = item
                else:
                    text, completed_event = item, None
                
                if self.interrupt_event.is_set():
                    logger.info("[SpeechWorker][Telemetry] Interrupted before start of speech.")
                    if completed_event:
                        completed_event.set()
                    self.queue.task_done()
                    continue
                
                if text:
                    emit_event("SPEAKING", {"text": text})
                    logger.info(f"[SpeechWorker][Telemetry] Processing speech text: '{text[:40]}...'")
                    
                    self.is_speaking = True
                    try:
                        tts_start = time.time()
                        logger.info(f"[SpeechWorker][Telemetry] Acquiring engine_lock on thread {threading.get_ident()}")
                        with self.engine_lock:
                            logger.info("[SpeechWorker][Telemetry] engine_lock acquired. Calling engine.say...")
                            engine.say(text)
                            logger.info("[SpeechWorker][Telemetry] engine.say returned. Calling engine.runAndWait...")
                            engine.runAndWait()
                            logger.info("[SpeechWorker][Telemetry] engine.runAndWait finished.")
                        tts_dur = time.time() - tts_start
                        self.last_tts_duration_sec = tts_dur
                        logger.info(f"[SpeechWorker][Telemetry] TTS playback completed successfully. duration={tts_dur:.2f} sec")
                    except Exception as e:
                        logger.error(f"[SpeechWorker][Telemetry] Exception during speech execution: {e}", exc_info=True)
                    finally:
                        self.is_speaking = False
                        logger.info("[SpeechWorker][Telemetry] Speaking state set to False.")
                
                if completed_event:
                    logger.info("[SpeechWorker][Telemetry] Setting completed_event.")
                    completed_event.set()
                    
                self.queue.task_done()
                logger.info("[SpeechWorker][Telemetry] Queue item task_done called.")
                
                if not self.interrupt_event.is_set():
                    logger.info("[SpeechWorker][Telemetry] Transitioning back to IDLE")
                    emit_event("IDLE")
            except Exception as exc:
                logger.error(f"[SpeechWorker][Telemetry] Error in main worker loop: {exc}", exc_info=True)
                time.sleep(1.0)

_worker: Optional[SpeechWorker] = None

def get_speech_worker() -> SpeechWorker:
    global _worker
    if _worker is None:
        _worker = SpeechWorker()
    return _worker
