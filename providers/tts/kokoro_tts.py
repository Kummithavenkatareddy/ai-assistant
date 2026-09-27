"""
[LEGACY / TEST ONLY]
Text-to-Speech (TTS) Engine abstraction and legacy Kokoro TTS implementation.
Production TTS path has been migrated to voice_runtime (TTSRuntime + AudioRuntime + AudioOutput).
Retained strictly for legacy backward-compatibility in tests.
"""

import time
import os
import queue
import threading
import asyncio
import traceback
import numpy as np
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, List

try:
    import pyaudio
except ImportError:
    pyaudio = None

from logs.logger import logger
from config.settings import load_settings, TTS_VOICE, TTS_PROVIDER


_SHARED_KOKORO = None
_SHARED_KOKORO_VOICES = []
_SHARED_KOKORO_LOCK = threading.RLock()

# Request ID counter for TTS lifecycle tracing
_tts_request_counter = 0
_tts_request_lock = threading.Lock()


def _generate_tts_request_id() -> str:
    """Generates a monotonically increasing TTS request ID for lifecycle tracing."""
    global _tts_request_counter
    with _tts_request_lock:
        _tts_request_counter += 1
        return f"TTS-DIFF-{_tts_request_counter:03d}"


class TextToSpeechEngine(ABC):
    """Abstract base class for Text-to-Speech engines."""

    @abstractmethod
    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """Enqueues text for asynchronous speech playback."""
        pass

    @abstractmethod
    def stream(self, text: str, voice: Optional[str] = None) -> None:
        """Streams audio chunks in real-time."""
        pass

    @abstractmethod
    def enqueue(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """Enqueues text to the playback queue."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stops the engine and background worker thread."""
        pass

    @abstractmethod
    def cancel(self) -> None:
        """Interrupts active playback and clears queued speech immediately."""
        pass

    @abstractmethod
    def is_speaking(self) -> bool:
        """Returns True if the engine is currently speaking or has queued speech."""
        pass

    def is_playback_active(self) -> bool:
        """Returns True strictly when audio is actively being output to physical speakers."""
        return False

    def start(self) -> bool:
        """Starts the TTS engine background worker thread (idempotent)."""
        return True

    @abstractmethod
    def health_check(self) -> Dict[str, Any]:
        """Returns health status of the TTS engine."""
        pass


class KokoroTTS(TextToSpeechEngine):
    """
    Primary Kokoro TTS implementation using kokoro-onnx.
    Provides natural female voice synthesis (default 'af_heart') and immediate barge-in.
    """

    def __init__(
        self,
        model_path: str = "models/kokoro/kokoro-v1.0.onnx",
        voices_path: str = "models/kokoro/voices-v1.0.bin",
        voice: Optional[str] = None,
        speed: float = 1.0,
        lang: str = "en-us"
    ):
        settings = load_settings()
        tts_cfg = settings.get("tts", {})

        self.model_path = tts_cfg.get("model_path", model_path)
        self.voices_path = tts_cfg.get("voices_path", voices_path)
        self.configured_voice = voice or tts_cfg.get("voice", TTS_VOICE or "af_heart")
        self.speed = float(tts_cfg.get("speed", speed))
        self.lang = tts_cfg.get("lang", lang)

        self._kokoro = _SHARED_KOKORO
        self._available_voices: List[str] = list(_SHARED_KOKORO_VOICES)
        self._selected_voice = self.configured_voice

        self._task_queue: queue.Queue = queue.Queue()
        self._interrupted = threading.Event()
        self._running = True
        self._is_speaking = False
        self._is_playback_active = False
        self.last_speech_end_time = 0.0
        self._active_request_id: Optional[str] = None

        self._init_kokoro()

        # Start persistent worker thread
        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="KokoroTTSWorkerThread"
        )
        self._worker_thread.start()
        logger.info(f"[KokoroTTS] Worker thread started. Active voice: '{self._selected_voice}'")

    def _init_kokoro(self) -> bool:
        global _SHARED_KOKORO, _SHARED_KOKORO_VOICES
        with _SHARED_KOKORO_LOCK:
            if _SHARED_KOKORO is not None:
                self._kokoro = _SHARED_KOKORO
                self._available_voices = _SHARED_KOKORO_VOICES
                return True

            if not os.path.exists(self.model_path) or not os.path.exists(self.voices_path):
                logger.warning(
                    f"[KokoroTTS] Model files not found at '{self.model_path}' or '{self.voices_path}'. "
                    "TTS will initialize on demand or run in degraded mode."
                )
                return False

            try:
                logger.info("[TTS] INITIALIZING")
                logger.info(f"[KokoroTTS] Initializing Kokoro model from '{self.model_path}'...")
                t0 = time.time()
                from kokoro_onnx import Kokoro
                _SHARED_KOKORO = Kokoro(self.model_path, self.voices_path)
                _SHARED_KOKORO_VOICES = _SHARED_KOKORO.get_voices()
                self._kokoro = _SHARED_KOKORO
                self._available_voices = _SHARED_KOKORO_VOICES

                # Select best female voice
                female_voices = [v for v in self._available_voices if v.startswith("af_") or v.startswith("bf_")]
                if self.configured_voice in self._available_voices:
                    self._selected_voice = self.configured_voice
                elif female_voices:
                    self._selected_voice = female_voices[0]
                elif self._available_voices:
                    self._selected_voice = self._available_voices[0]

                logger.info(
                    f"[KokoroTTS] Kokoro initialized in {time.time()-t0:.2f}s. "
                    f"Selected female voice: '{self._selected_voice}' (total voices: {len(self._available_voices)})"
                )
                logger.info(f"[TTS] READY voice={self._selected_voice}")
                return True
            except Exception as exc:
                logger.error(f"[KokoroTTS] Failed to initialize Kokoro: {exc}", exc_info=True)
                self._kokoro = None
                return False

    def start(self) -> bool:
        """Idempotent start lifecycle method for TTS engine."""
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._running = True
            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name="KokoroTTSWorkerThread"
            )
            self._worker_thread.start()
            logger.info(f"[KokoroTTS] Worker thread started. Active voice: '{self._selected_voice}'")
        return True

    def initialize(self) -> bool:
        """Alias for _init_kokoro and start."""
        self._init_kokoro()
        return self.start()

    async def _synthesize_and_play_stream(self, text: str, request_id: str = "UNKNOWN") -> dict:
        """Streams audio generation chunk-by-chunk with immediate cancellation check and safe PortAudio playback."""
        from services.audio.audio_utils import AudioDeviceManager, validate_audio_device
        pid = os.getpid()
        thread_name = threading.current_thread().name
        p = AudioDeviceManager.get_pyaudio()
        stream = None
        synthesis_ms = 0.0
        t_start = time.time()
        first_chunk = True
        total_samples = 0
        gen_sample_rate = 24000
        t_playback_start = None
        all_pcm_samples = []  # Collect for RMS/peak diagnostics
        out_dev = None
        chunk_index = 0
        t_gen_start = time.time()
        try:
            # Check for non-Latin / Indic characters that cause Kokoro phonemizer looping
            has_unsupported_script = any(
                ('\u0c00' <= c <= '\u0c7f') or ('\u0900' <= c <= '\u097f') or ('\u0600' <= c <= '\u06ff')
                for c in text
            )
            if has_unsupported_script:
                logger.warning(
                    f"[TTS][{request_id}][UNSUPPORTED_SCRIPT_WARNING] Text contains non-Latin/Indic characters. "
                    f"Kokoro '{self._selected_voice}' (lang={self.lang}) phonemizer cannot map this script accurately, "
                    f"which causes phoneme explosion and excessive duration."
                )

            logger.info(f"[TTS][{request_id}][SYNTH_START] text=\"{text[:60]}\" thread={thread_name} pid={pid}")
            logger.info(f"[TTS][{request_id}][INTERRUPTED_STATE] {self._interrupted.is_set()}")
            logger.info("[TTS] SYNTHESIS_STARTED")
            async for samples, sample_rate in self._kokoro.create_stream(
                text,
                voice=self._selected_voice,
                speed=self.speed,
                lang=self.lang
            ):
                gen_sample_rate = sample_rate
                total_samples += len(samples)
                all_pcm_samples.append(samples.copy())
                chunk_index += 1
                chunk_dur = len(samples) / float(sample_rate) if sample_rate else 0.0
                logger.info(
                    f"[KOKORO_CHUNK] request_id={request_id} chunk={chunk_index} "
                    f"type={type(samples).__name__} shape={getattr(samples, 'shape', (len(samples),))} "
                    f"dtype={getattr(samples, 'dtype', 'float')} sr={sample_rate} "
                    f"samples={len(samples)} dur={chunk_dur:.3f}s"
                )

                if first_chunk:
                    synthesis_ms = (time.time() - t_start) * 1000
                    first_chunk = False
                    logger.info(f"[TTS][{request_id}][SYNTH_COMPLETE] first_chunk_ms={synthesis_ms:.1f} sample_rate={sample_rate}")
                    logger.info(f"[TTS][{request_id}][INTERRUPTED_STATE] {self._interrupted.is_set()}")
                    if p is not None and stream is None:
                        out_dev = AudioDeviceManager.get_output_device(p, caller="KokoroTTS", purpose="speech_synthesis")
                        val_res = validate_audio_device(
                            p,
                            direction="OUTPUT",
                            device_index=out_dev.device_index,
                            rate=sample_rate,
                            channels=2
                        )
                        if val_res.get("status") != "VALID":
                            logger.error(
                                f"[TTS_AUDIO]\n"
                                f"OUTPUT_DEVICE_INVALID\n"
                                f"action=SKIP_PLAYBACK\n"
                                f"reason=\"{val_res.get('reason', 'Device validation failed')}\""
                            )
                            logger.warning(
                                f"[TTS]\n"
                                f"PLAYBACK_FAILED\n"
                                f"reason=\"Output device validation failed\"\n"
                                f"recoverable=true"
                            )
                        else:
                            try:
                                logger.info(f"[TTS][{request_id}][STREAM_OPEN] device_index={out_dev.device_index} device_name=\"{out_dev.name}\" host_api=\"{out_dev.hostapi}\" rate={sample_rate} channels=2 format=paInt16 frames_per_buffer=1024")
                                stream = p.open(
                                    format=pyaudio.paInt16,
                                    channels=2,
                                    rate=sample_rate,
                                    output=True,
                                    output_device_index=out_dev.device_index,
                                    frames_per_buffer=1024
                                )
                                self._is_playback_active = True
                                t_playback_start = time.time()
                                logger.info(f"[TTS_PLAYBACK_ACTIVE] set=True request_id={request_id} device_index={out_dev.device_index} device_name=\"{out_dev.name}\" host_api=\"{out_dev.hostapi}\"")
                                logger.info(f"[TTS][{request_id}][STREAM_START] interrupted={self._interrupted.is_set()}")
                                logger.info(f"[TTS][INTERRUPTION] before_playback={self._interrupted.is_set()}")
                                logger.info("[TTS] PLAYBACK_STARTED")
                            except Exception as open_err:
                                logger.error(
                                    f"[TTS_AUDIO]\n"
                                    f"OUTPUT_DEVICE_INVALID\n"
                                    f"action=SKIP_PLAYBACK\n"
                                    f"reason=\"{open_err}\""
                                )
                                logger.warning(
                                    f"[TTS]\n"
                                    f"PLAYBACK_FAILED\n"
                                    f"reason=\"{open_err}\"\n"
                                    f"recoverable=true"
                                )
                                stream = None

                if self._interrupted.is_set():
                    logger.info(f"[TTS][{request_id}][INTERRUPTED_STATE] True (during synthesis loop)")
                    logger.info("[KokoroTTS] Streaming synthesis interrupted by user barge-in.")
                    break

                if stream is not None and len(samples) > 0:
                    # Apply gentle peak boost so Kokoro is loud and clear (not whisper-quiet)
                    peak = float(np.max(np.abs(samples)))
                    gain = min(0.92 / max(peak, 1e-4), 2.5) if peak > 0 else 1.0
                    boosted = np.clip(samples * gain, -1.0, 1.0)
                    audio_int16 = (boosted * 32767.0).astype(np.int16)
                    # Convert mono to stereo (2-channel) for full acoustic power across both physical speakers
                    stereo_int16 = np.column_stack((audio_int16, audio_int16))
                    audio_bytes = stereo_int16.tobytes()
                    chunk_size = 4096
                    offset = 0
                    logger.info(f"[TTS][{request_id}][WRITE_BEGIN] chunk_samples={len(samples)} bytes={len(audio_bytes)} interrupted={self._interrupted.is_set()}")
                    while offset < len(audio_bytes):
                        if self._interrupted.is_set():
                            logger.info(f"[TTS][{request_id}][INTERRUPTED_STATE] True (during write loop)")
                            logger.info(f"[TTS][INTERRUPTION] during_playback=True")
                            break
                        stream.write(audio_bytes[offset:offset + chunk_size])
                        offset += chunk_size
                    logger.info(f"[TTS][{request_id}][WRITE_END] bytes_written={offset} interrupted={self._interrupted.is_set()}")

            # Log Generation identity & metrics
            t_gen_end = time.time()
            all_pcm = np.concatenate(all_pcm_samples) if all_pcm_samples else np.array([], dtype=np.float32)
            logger.info(
                f"[KOKORO_GENERATION] request_id={request_id} text=\"{text[:60]}\" text_length={len(text)} "
                f"generation_start={t_gen_start:.3f} generation_end={t_gen_end:.3f} "
                f"output_shape={all_pcm.shape} output_dtype={all_pcm.dtype} "
                f"output_samples={len(all_pcm)} output_duration={len(all_pcm)/max(gen_sample_rate, 1):.3f} "
                f"python_object_id={id(all_pcm)} buffer_id={hex(id(all_pcm))}"
            )

            # Save exact PCM to debug_live_TTS-DIFF.wav
            if len(all_pcm) > 0:
                try:
                    import scipy.io.wavfile as wavfile
                    peak = float(np.max(np.abs(all_pcm)))
                    gain = min(0.92 / max(peak, 1e-4), 2.5) if peak > 0 else 1.0
                    boosted = np.clip(all_pcm * gain, -1.0, 1.0)
                    audio_int16 = (boosted * 32767.0).astype(np.int16)
                    stereo_int16 = np.column_stack((audio_int16, audio_int16))
                    wav_path = os.path.abspath("debug_live_TTS-DIFF.wav")
                    wavfile.write(wav_path, gen_sample_rate, stereo_int16)
                    logger.info(f"[TTS][{request_id}][PCM_SAVED] path=\"{wav_path}\" bytes={len(stereo_int16.tobytes())} samples={len(stereo_int16)}")
                except Exception as save_err:
                    logger.warning(f"[TTS][{request_id}] Failed to save debug_live_TTS-DIFF.wav: {save_err}")

            # Log PCM diagnostics
            if len(all_pcm) > 0:
                pcm_rms = float(np.sqrt(np.mean(all_pcm ** 2)))
                pcm_peak = float(np.max(np.abs(all_pcm)))
                pcm_nonzero = float(np.count_nonzero(np.abs(all_pcm) > 0.001)) / max(len(all_pcm), 1)
                logger.info(
                    f"[TTS][{request_id}][PCM_READY] sample_rate={gen_sample_rate} channels=2 dtype=int16 "
                    f"sample_count={total_samples} duration_sec={total_samples / max(gen_sample_rate, 1):.3f} "
                    f"RMS={pcm_rms:.6f} peak={pcm_peak:.6f} nonzero_ratio={pcm_nonzero:.4f}"
                )

            # Drain physical audio buffer before stopping the stream
            logger.info(f"[TTS][{request_id}][DRAIN_BEGIN] interrupted={self._interrupted.is_set()}")
            logger.info(f"[TTS][INTERRUPTION] before_drain={self._interrupted.is_set()}")
            if stream is not None and total_samples > 0 and not self._interrupted.is_set():
                total_duration_sec = total_samples / float(max(gen_sample_rate, 1))
                elapsed_playback = (time.time() - t_playback_start) if t_playback_start else 0.0
                remaining_drain = max(0.0, total_duration_sec - elapsed_playback)
                if remaining_drain > 0:
                    logger.debug(f"[KokoroTTS] Draining audio stream: {remaining_drain:.2f}s remaining of {total_duration_sec:.2f}s total")
                    self._interrupted.wait(timeout=remaining_drain + 0.15)
            logger.info(f"[TTS][{request_id}][DRAIN_END] interrupted={self._interrupted.is_set()}")
            logger.info(f"[TTS][INTERRUPTION] after_drain={self._interrupted.is_set()}")

            logger.info("[TTS] PLAYBACK_COMPLETED")
        except Exception as exc:
            logger.error(
                f"[TTS]\n"
                f"PLAYBACK_FAILED\n"
                f"reason=\"{exc}\"\n"
                f"recoverable=true"
            )
            logger.error(f"[KokoroTTS] Streaming playback error: {exc}")
        finally:
            self._is_playback_active = False
            logger.info(f"[TTS_PLAYBACK_ACTIVE] set=False request_id={request_id}")
            if stream is not None:
                try:
                    logger.info(f"[TTS][{request_id}][STREAM_STOP]")
                    stream.stop_stream()
                    logger.info(f"[TTS][{request_id}][STREAM_CLOSE]")
                    stream.close()
                except Exception:
                    pass

        total_elapsed_ms = (time.time() - t_start) * 1000
        if first_chunk:
            synthesis_ms = total_elapsed_ms
        playback_wait_ms = (time.time() - t_playback_start) * 1000 if t_playback_start else total_elapsed_ms
        duration_ms = (total_samples / max(gen_sample_rate, 1)) * 1000.0

        return {
            "request_id": request_id,
            "synthesis_ms": synthesis_ms,
            "playback_ms": total_elapsed_ms,
            "playback_wait_ms": playback_wait_ms,
            "actual_playback_ms": playback_wait_ms,
            "generated_sample_rate": gen_sample_rate,
            "playback_sample_rate": gen_sample_rate,
            "duration_ms": duration_ms,
            "total_samples": total_samples,
            "interrupted": self._interrupted.is_set(),
            "output_device": out_dev.name if out_dev else "NONE",
            "output_device_index": out_dev.device_index if out_dev else -1,
            "output_host_api": out_dev.hostapi if out_dev else "NONE",
            "thread": thread_name,
            "pid": pid,
        }

    def _worker_loop(self) -> None:
        """Persistent speech queue consumer loop."""
        while self._running:
            try:
                try:
                    item = self._task_queue.get(timeout=0.2)
                except queue.Empty:
                    continue

                if item is None:
                    self._task_queue.task_done()
                    break

                if len(item) == 5:
                    text, completed_event, interrupt_req, enqueued_at, request_id = item
                elif len(item) == 4:
                    text, completed_event, interrupt_req, enqueued_at = item
                    request_id = _generate_tts_request_id()
                elif len(item) == 3:
                    text, completed_event, interrupt_req = item
                    enqueued_at = time.time()
                    request_id = _generate_tts_request_id()
                else:
                    text, completed_event = item[0], item[1]
                    interrupt_req = False
                    enqueued_at = time.time()
                    request_id = _generate_tts_request_id()

                self._active_request_id = request_id

                if interrupt_req:
                    logger.info(f"[TTS][{request_id}][INTERRUPT] source=worker_interrupt_request thread={threading.current_thread().name} reason=interrupt_req_flag timestamp={time.time():.3f}")
                    self._interrupted.set()
                    while not self._task_queue.empty():
                        try:
                            drained = self._task_queue.get_nowait()
                            if isinstance(drained, tuple) and len(drained) >= 2 and hasattr(drained[1], "set"):
                                if drained[1]:
                                    drained[1].set()
                            self._task_queue.task_done()
                        except queue.Empty:
                            break
                    if completed_event:
                        completed_event.set()
                    self._task_queue.task_done()
                    self._interrupted.clear()
                    continue

                if not text or not text.strip():
                    logger.warning("[TTS] Discarding empty speech string in worker.")
                    if completed_event:
                        completed_event.set()
                    self._task_queue.task_done()
                    continue

                # Log concurrency state
                logger.info(
                    f"[TTS][{request_id}][CONCURRENCY] active_request={request_id} "
                    f"queue_length={self._task_queue.qsize()} "
                    f"worker_thread={threading.current_thread().name} "
                    f"is_speaking={self._is_speaking}"
                )
                logger.info(f"[TTS][{request_id}][WORKER_START] text=\"{text[:60]}\" queue_latency_ms={(time.time() - enqueued_at) * 1000:.1f}")
                logger.info(f"[TTS][{request_id}][INTERRUPTED_STATE] {self._interrupted.is_set()}")

                self._interrupted.clear()
                self._is_speaking = True
                queue_latency_ms = (time.time() - enqueued_at) * 1000
                try:
                    from core.events import emit_event
                    emit_event("SPEAKING", {"text": text, "voice": self._selected_voice})

                    if self._init_kokoro():
                        logger.info(f"[KokoroTTS] Synthesizing ('{self._selected_voice}'): '{text[:60]}...'")
                        metrics = asyncio.run(self._synthesize_and_play_stream(text, request_id=request_id))
                        logger.info(
                            f"[TTS]\n"
                            f"provider=KOKORO\n"
                            f"voice={self._selected_voice}\n"
                            f"text_length={len(text)}\n"
                            f"queue_latency_ms={queue_latency_ms:.1f}\n"
                            f"synthesis_ms={metrics['synthesis_ms']:.1f}\n"
                            f"playback_ms={metrics['playback_ms']:.1f}\n"
                            f"generated_sample_rate={metrics['generated_sample_rate']}\n"
                            f"playback_sample_rate={metrics['playback_sample_rate']}\n"
                            f"duration_ms={metrics['duration_ms']:.1f}\n"
                            f"actual_playback_ms={metrics['actual_playback_ms']:.1f}\n"
                            f"interrupted={metrics.get('interrupted', False)}\n"
                            f"request_id={request_id}"
                        )
                    else:
                        logger.warning(f"[KokoroTTS] Fallback speech simulation: '{text[:60]}...'")
                        time.sleep(min(len(text) * 0.03, 0.5))
                        playback_ms = min(len(text) * 0.03, 0.5) * 1000
                        logger.info(
                            f"[TTS]\n"
                            f"provider=KOKORO\n"
                            f"voice={self._selected_voice}\n"
                            f"text_length={len(text)}\n"
                            f"queue_latency_ms={queue_latency_ms:.1f}\n"
                            f"synthesis_ms=0.0\n"
                            f"playback_ms={playback_ms:.1f}\n"
                            f"generated_sample_rate=24000\n"
                            f"playback_sample_rate=24000\n"
                            f"duration_ms={playback_ms:.1f}\n"
                            f"actual_playback_ms={playback_ms:.1f}\n"
                            f"request_id={request_id}"
                        )
                except Exception as exc:
                    logger.error(f"[KokoroTTS] Error during speech synthesis: {exc}", exc_info=True)
                finally:
                    self._is_speaking = False
                    self.last_speech_end_time = time.time()
                    logger.info(f"[TTS][{request_id}][WORKER_END] interrupted={self._interrupted.is_set()}")
                    logger.info(f"[TTS][{request_id}][INTERRUPTED_STATE] {self._interrupted.is_set()}")
                    self._active_request_id = None
                    if completed_event:
                        completed_event.set()
                    self._task_queue.task_done()

            except Exception as exc:
                logger.error(f"[KokoroTTS] Unexpected loop error: {exc}", exc_info=True)
                time.sleep(0.05)

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        self.enqueue(text, completed_event)

    def enqueue(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        if not text or not text.strip():
            logger.warning("[TTS] Discarding empty speech enqueue request.")
            if completed_event:
                completed_event.set()
            return
        request_id = _generate_tts_request_id()
        logger.info(f"[TTS][{request_id}][QUEUE] text=\"{text[:60]}\" thread={threading.current_thread().name} pid={os.getpid()}")
        logger.info(
            f"[TTS][{request_id}][CONCURRENCY] queue_length={self._task_queue.qsize()} "
            f"is_speaking={self._is_speaking} active_request={self._active_request_id} "
            f"policy={'QUEUE' if not self._is_speaking else 'QUEUE_BEHIND_ACTIVE'}"
        )
        logger.info(f"[TTS] QUEUED text=\"{text[:60]}\"")
        self._task_queue.put((text, completed_event, False, time.time(), request_id))

    def stream(self, text: str, voice: Optional[str] = None) -> None:
        self.speak(text)

    def cancel(self) -> None:
        """Interrupts active speech and flushes the queue immediately."""
        caller_stack = traceback.extract_stack(limit=4)
        caller_info = f"{caller_stack[-2].filename}:{caller_stack[-2].lineno}:{caller_stack[-2].name}" if len(caller_stack) >= 2 else "unknown"
        active_req = self._active_request_id or "NONE"
        logger.info(
            f"[TTS][INTERRUPT] request_id={active_req} source=KokoroTTS.cancel "
            f"thread={threading.current_thread().name} reason=cancel_called "
            f"caller={caller_info} timestamp={time.time():.3f}"
        )
        logger.info("[KokoroTTS] Cancel / Barge-in requested.")
        self._interrupted.set()
        while not self._task_queue.empty():
            try:
                item = self._task_queue.get_nowait()
                if isinstance(item, tuple) and len(item) >= 2 and hasattr(item[1], "set") and item[1]:
                    item[1].set()
                self._task_queue.task_done()
            except queue.Empty:
                break

    def stop(self) -> None:
        logger.info(f"[TTS][INTERRUPT] request_id={self._active_request_id or 'NONE'} source=KokoroTTS.stop thread={threading.current_thread().name} reason=engine_stop timestamp={time.time():.3f}")
        self._running = False
        self.cancel()
        self._task_queue.put(None)

    def is_speaking(self) -> bool:
        return self._is_speaking or not self._task_queue.empty()

    def is_playback_active(self) -> bool:
        return self._is_playback_active

    def is_speaking_or_cooldown(self, cooldown_sec: float = 0.3) -> bool:
        if self.is_speaking():
            return True
        return (time.time() - self.last_speech_end_time) < cooldown_sec

    def health_check(self) -> Dict[str, Any]:
        return {
            "provider": "kokoro",
            "voice": self._selected_voice,
            "speed": self.speed,
            "status": "READY" if self._kokoro is not None else "DEGRADED",
            "available_voices": len(self._available_voices),
            "speaking": self._is_speaking
        }


class SAPITTS(TextToSpeechEngine):
    """Fallback SAPI/pyttsx3 Text-to-Speech Engine."""

    def __init__(self):
        self._task_queue: queue.Queue = queue.Queue()
        self._interrupted = threading.Event()
        self._running = True
        self._is_speaking = False
        self.last_speech_end_time = 0.0

        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="SAPITTSWorkerThread"
        )
        self._worker_thread.start()
        logger.info("[SAPITTS] SAPI fallback TTS initialized.")

    def _worker_loop(self) -> None:
        import pyttsx3
        try:
            engine = pyttsx3.init()
        except Exception:
            engine = None

        while self._running:
            try:
                try:
                    item = self._task_queue.get(timeout=0.2)
                except queue.Empty:
                    continue

                if item is None:
                    self._task_queue.task_done()
                    break

                text, completed_event = item[0], item[1]
                if not text or not text.strip():
                    if completed_event:
                        completed_event.set()
                    self._task_queue.task_done()
                    continue

                self._is_speaking = True
                t0 = time.time()
                try:
                    if engine:
                        engine.say(text)
                        engine.runAndWait()
                    else:
                        time.sleep(min(len(text) * 0.03, 0.5))
                    dur_ms = (time.time() - t0) * 1000
                    logger.info(
                        f"[TTS]\n"
                        f"provider=SAPI\n"
                        f"text_length={len(text)}\n"
                        f"playback_ms={dur_ms:.1f}"
                    )
                except Exception as exc:
                    logger.error(f"[SAPITTS] Playback error: {exc}")
                finally:
                    self._is_speaking = False
                    self.last_speech_end_time = time.time()
                    if completed_event:
                        completed_event.set()
                    self._task_queue.task_done()

            except Exception as exc:
                logger.error(f"[SAPITTS] Worker error: {exc}")
                time.sleep(0.05)

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        self.enqueue(text, completed_event)

    def enqueue(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        if not text or not text.strip():
            if completed_event:
                completed_event.set()
            return
        self._task_queue.put((text, completed_event))

    def stream(self, text: str, voice: Optional[str] = None) -> None:
        self.speak(text)

    def cancel(self) -> None:
        self._interrupted.set()
        while not self._task_queue.empty():
            try:
                item = self._task_queue.get_nowait()
                if isinstance(item, tuple) and len(item) >= 2 and item[1]:
                    item[1].set()
                self._task_queue.task_done()
            except queue.Empty:
                break

    def stop(self) -> None:
        self._running = False
        self.cancel()
        self._task_queue.put(None)

    def is_speaking(self) -> bool:
        return self._is_speaking or not self._task_queue.empty()

    def health_check(self) -> Dict[str, Any]:
        return {"provider": "sapi", "status": "READY", "speaking": self._is_speaking}


_tts_engine_instance: Optional[TextToSpeechEngine] = None
_tts_lock = threading.Lock()


def get_tts_engine() -> TextToSpeechEngine:
    global _tts_engine_instance
    if _tts_engine_instance is None:
        with _tts_lock:
            if _tts_engine_instance is None:
                settings = load_settings()
                provider = settings.get("tts", {}).get("provider", TTS_PROVIDER or "kokoro").lower().strip()
                if provider == "sapi":
                    _tts_engine_instance = SAPITTS()
                else:
                    _tts_engine_instance = KokoroTTS()
    return _tts_engine_instance
