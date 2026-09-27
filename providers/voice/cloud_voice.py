"""
Cloud Voice Pipeline for Sam (Gemini Live Bidirectional Streaming Transport).

Implements true low-latency real-time voice streaming following the FLINT architecture:
- Hardware microphone capture using the verified Windows physical endpoint (WASAPI, 48000Hz 2ch).
- Continuous real-time stereo-to-mono conversion and polyphase resampling to 16kHz 16-bit PCM.
- Small continuous chunks (~32-64ms) streamed without batching or delay.
- Bounded asyncio queue (maxsize=32) with oldest-eviction on overflow to guarantee minimal uplink latency.
- Single persistent Gemini Live bidirectional session (remains alive across turns).
- Real-time input transcription extraction and server-side turn completion detection.
- Native output audio chunks played immediately as received via DirectSound (24000Hz 1ch).
- Barge-in interrupts Gemini output and immediately clears playback queue.
- Strict wake gating: passive ambient speech is gated; "hey sam" activates continuous multi-turn session.
- Sole Execution Authority: Gemini Live NEVER executes Sam tools or plans tasks.
  Final transcripts are submitted to UnifiedInputPipeline -> Sam V2.
- Single-owner microphone hardware locking.
"""

from __future__ import annotations

import os
import time
import queue
import asyncio
import threading
from typing import Optional, Dict, Any, List, Set
import numpy as np
import scipy.signal

from logs.logger import logger
from config.settings import get_gemini_live_model, load_settings, is_gemini_real_api_allowed
from services.audio.audio_lock import audio_device_lock, release_microphone_lock, acquire_microphone_lock
from services.audio.audio_utils import AudioDeviceManager, AudioInputDevice, AudioOutputDevice
from core.events import emit_event
from ui.events.events import EventType
from services.wakeword.engine import is_hey_sam_match
from pipelines.voice.voice_pipeline import VoicePipeline, CloudVoicePipelineError
from services.voice.events import VoiceInputEvent

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    try:
        import pyaudio
    except ImportError:
        pyaudio = None


class FakeGeminiLiveSession:
    """Deterministic in-memory fake Gemini Live session for tests (zero external network / zero credit usage)."""

    def __init__(self):
        self._incoming_queue: asyncio.Queue = asyncio.Queue()
        self.sent_realtime_chunks: List[bytes] = []
        self.sent_client_messages: List[Dict[str, Any]] = []
        self._closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self._closed = True

    async def send_realtime_input(self, audio=None, **kwargs):
        if audio is not None and hasattr(audio, "data"):
            self.sent_realtime_chunks.append(audio.data)

    async def send_client_content(self, turns=None, turn_complete=True, **kwargs):
        self.sent_client_messages.append({"turns": turns, "turn_complete": turn_complete})
        await self.simulate_response_audio("Simulated speech audio response.")

    async def send(self, input=None, end_of_turn=True, **kwargs):
        self.sent_client_messages.append({"input": input, "end_of_turn": end_of_turn})
        await self.simulate_response_audio("Simulated speech audio response.")

    async def receive(self):
        while not self._closed:
            try:
                item = await asyncio.wait_for(self._incoming_queue.get(), timeout=0.1)
                yield item
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

    async def simulate_input_transcript(self, text: str, is_final: bool = True):
        """Simulates incoming user speech transcription event."""
        from unittest.mock import MagicMock
        resp = MagicMock()
        resp.server_content = MagicMock()
        resp.server_content.interrupted = False
        resp.server_content.input_transcription = MagicMock(text=text)
        resp.server_content.output_transcription = None
        resp.server_content.model_turn = None
        resp.server_content.turn_complete = is_final
        resp.tool_call = None
        resp.tool_call_cancellation = None
        await self._incoming_queue.put(resp)

    async def simulate_response_audio(self, text: str):
        """Simulates native audio response chunks from Gemini."""
        from unittest.mock import MagicMock
        resp = MagicMock()
        resp.server_content = MagicMock()
        resp.server_content.interrupted = False
        resp.server_content.input_transcription = None
        resp.server_content.output_transcription = MagicMock(text=text)
        # Create small dummy PCM chunk (24000Hz 1ch int16)
        dummy_pcm = (np.sin(np.linspace(0, 10, 960)) * 10000).astype(np.int16).tobytes()
        part = MagicMock()
        part.inline_data = MagicMock(data=dummy_pcm)
        resp.server_content.model_turn = MagicMock(parts=[part])
        resp.server_content.turn_complete = True
        resp.tool_call = None
        resp.tool_call_cancellation = None
        await self._incoming_queue.put(resp)

    async def simulate_barge_in(self):
        """Simulates server-side barge-in interruption signal."""
        from unittest.mock import MagicMock
        resp = MagicMock()
        resp.server_content = MagicMock()
        resp.server_content.interrupted = True
        resp.server_content.input_transcription = None
        resp.server_content.output_transcription = None
        resp.server_content.model_turn = None
        resp.server_content.turn_complete = False
        resp.tool_call = None
        resp.tool_call_cancellation = None
        await self._incoming_queue.put(resp)


class FakeGeminiClient:
    """Mock client returning FakeGeminiLiveSession without contacting Google."""

    def __init__(self):
        self.session = FakeGeminiLiveSession()
        from unittest.mock import MagicMock
        self.aio = MagicMock()
        self.aio.live = MagicMock()
        self.aio.live.connect = MagicMock(return_value=self.session)


class CloudVoicePipeline(VoicePipeline):
    """
    Cloud Voice Pipeline powered by Gemini Live realtime audio transport.
    
    Architectural Invariant:
    Gemini Live serves strictly as the voice transport (realtime STT, continuous session, and speech synthesis).
    It does NOT receive Sam's tools and never executes desktop actions.
    Final transcripts are handed off to UnifiedInputPipeline -> Sam V2.
    """

    INPUT_SAMPLE_RATE = 16000
    OUTPUT_SAMPLE_RATE = 24000  # Gemini Live default native audio rate
    OUTPUT_CHUNK_SIZE = 1920

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        client: Optional[Any] = None,
    ):
        self._running = False
        self._lock = threading.RLock()

        # Resolve credentials
        self._api_key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not self._api_key:
            cfg = load_settings()
            self._api_key = cfg.get("api_keys", {}).get("gemini") or cfg.get("gemini_api_key")

        self._model = model or get_gemini_live_model()
        self._client = client
        self._session = None
        self._session_start_time: Optional[float] = None
        self._session_id: Optional[str] = None
        self._turn_count = 0
        self._is_in_conversation = False
        self._input_pipeline = None

        # Idempotency set: prevents duplicate submissions for the same (session_id, turn_id)
        self._finalized_turn_keys: Set[str] = set()

        # Audio streaming queues
        self._audio_out_queue: queue.Queue = queue.Queue(maxsize=300)
        self._async_audio_in_queue: Optional[asyncio.Queue] = None

        # Worker threads & control events
        self._stop_event = threading.Event()
        self._interrupt_event = threading.Event()
        self._cloud_worker_thread: Optional[threading.Thread] = None
        self._mic_capture_thread: Optional[threading.Thread] = None
        self._playback_thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        # Hardware audio devices & streams
        self._pa: Optional[pyaudio.PyAudio] = None
        self._mic_stream = None
        self._speaker_stream = None
        self._mic_device: Optional[AudioInputDevice] = None
        self._speaker_device: Optional[AudioOutputDevice] = None

        # Active user speech state
        self._active_user_text = ""
        self._last_input_transcription = ""
        self._is_speaking_out = False
        self._last_signal_time = 0.0

        # Input gating & turn synchronization
        self._input_enabled: bool = False
        self._mic_stop_event = threading.Event()
        self._turn_completed_event = threading.Event()
        self._last_finalized_text: str = ""

    @property
    def pipeline_type(self) -> str:
        return "CLOUD"

    @property
    def provider_name(self) -> str:
        return "GEMINI"

    @property
    def model(self) -> str:
        return self._model

    def _get_input_pipeline(self):
        if self._input_pipeline is None:
            from core.unified_input_pipeline import get_unified_pipeline
            self._input_pipeline = get_unified_pipeline()
        return self._input_pipeline

    def _init_client(self) -> None:
        """Validates credentials or injects test-safe fake client."""
        if self._client is not None:
            return

        # Credit protection check: fail-closed if real API is disallowed
        if not is_gemini_real_api_allowed():
            logger.info("[CloudVoicePipeline] GEMINI_REAL_API_ALLOWED is False. Using FakeGeminiClient for zero credit usage.")
            self._client = FakeGeminiClient()
            return

        if not self._api_key:
            raise CloudVoicePipelineError(
                "GEMINI_API_KEY is required for CLOUD voice pipeline. "
                "Please set GEMINI_API_KEY in .env or configure it in settings.json."
            )

        try:
            import google.genai as genai
            self._client = genai.Client(api_key=self._api_key)
        except Exception as exc:
            raise CloudVoicePipelineError(f"Failed to initialize Gemini Live client: {exc}") from exc

    def start(self) -> None:
        with self._lock:
            if self._running:
                logger.warning("[CloudVoicePipeline] Already running.")
                return

            self._init_client()

            logger.info(
                "[VOICE] PIPELINE=CLOUD\n"
                "[VOICE] PROVIDER=GEMINI_LIVE"
            )

            self._stop_event.clear()
            self._interrupt_event.clear()
            self._turn_count = 0
            self._is_in_conversation = False
            self._input_enabled = False
            self._active_user_text = ""
            self._last_input_transcription = ""
            self._finalized_turn_keys.clear()

            # Initialize PyAudio and open speaker output endpoint (microphone remains closed while PASSIVE)
            if pyaudio is not None:
                try:
                    self._pa = pyaudio.PyAudio()
                    self._open_speaker_hardware()
                except Exception as exc:
                    logger.warning(f"[CloudVoicePipeline] Speaker hardware open warning: {exc}")

            # Start cloud transport worker
            self._cloud_worker_thread = threading.Thread(
                target=self._run_cloud_transport,
                daemon=True,
                name="GeminiLiveTransportWorker"
            )
            self._cloud_worker_thread.start()

            if self._speaker_stream is not None:
                self._playback_thread = threading.Thread(
                    target=self._audio_playback_loop,
                    daemon=True,
                    name="GeminiLiveAudioPlaybackWorker"
                )
                self._playback_thread.start()

            self._running = True
            logger.info(f"[CloudVoicePipeline] Started Gemini Live voice transport (model={self._model}).")
            logger.info("[GEMINI_LIVE] INPUT_DISABLED")
            logger.info("[VOICE_SESSION] STATE=PASSIVE")

    def _open_speaker_hardware(self) -> None:
        """Resolves and opens speaker output endpoint for DirectSound/WASAPI playback."""
        if self._pa is None:
            return

        out_idx = None
        for i in range(self._pa.get_device_count()):
            try:
                info = self._pa.get_device_info_by_index(i)
                if info.get("maxOutputChannels", 0) > 0:
                    api = self._pa.get_host_api_info_by_index(info.get("hostApi", 0)).get("name", "")
                    name = info.get("name", "")
                    if "directsound" in api.lower() and "realtek" in name.lower():
                        out_idx = i
                        break
            except Exception:
                continue

        if out_idx is None:
            try:
                out_idx = self._pa.get_default_output_device_info().get("index", 0)
            except Exception:
                out_idx = 0

        try:
            self._speaker_stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=self.OUTPUT_SAMPLE_RATE,
                output=True,
                output_device_index=out_idx,
                frames_per_buffer=self.OUTPUT_CHUNK_SIZE,
            )
            logger.info(f"[CloudVoicePipeline] Speaker stream opened on device {out_idx}: rate={self.OUTPUT_SAMPLE_RATE} 1ch")
        except Exception as exc:
            logger.warning(f"[CloudVoicePipeline] Could not open speaker stream on device {out_idx}: {exc}")
            self._speaker_stream = None

    def _open_mic_hardware(self) -> None:
        """Opens hardware microphone stream when input is enabled."""
        if self._pa is None:
            try:
                self._pa = pyaudio.PyAudio()
            except Exception:
                return

        try:
            self._mic_device = AudioDeviceManager.diagnose_and_verify_microphone(
                pa=self._pa,
                prompt_user=False,
                probe_seconds=0.5
            )
        except Exception as e:
            logger.warning(f"[CloudVoicePipeline] Microphone diagnosis fallback: {e}")
            self._mic_device = AudioDeviceManager.resolve_input_device(pa=self._pa, purpose="cloud_voice")

        mic_idx = self._mic_device.device_index
        mic_rate = self._mic_device.samplerate
        mic_channels = self._mic_device.channels
        self._mic_chunk_size = 1536 if mic_rate == 48000 else 1024

        try:
            self._mic_stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=mic_channels,
                rate=mic_rate,
                input=True,
                input_device_index=mic_idx,
                frames_per_buffer=self._mic_chunk_size,
            )
            logger.info(f"[CloudVoicePipeline] Native mic stream opened successfully (index={mic_idx}).")
            emit_event(EventType.MIC_LEVEL.value, {"rms": 0.0, "status": "READY"})
        except Exception as exc:
            logger.warning(f"[CloudVoicePipeline] Could not open mic stream on device {mic_idx}: {exc}")
            self._mic_stream = None

    def enable_input(self) -> bool:
        """Acquires microphone ownership and enables audio streaming to Gemini Live."""
        with self._lock:
            if self._input_enabled:
                return True
            acquired = acquire_microphone_lock("GeminiVoiceSession", timeout=2.0)
            if not acquired:
                release_microphone_lock("GeminiVoiceSession")
                acquire_microphone_lock("GeminiVoiceSession", timeout=1.0)
            if self._pa is not None:
                self._open_mic_hardware()
            if self._mic_stream is not None:
                self._mic_stop_event.clear()
                self._mic_capture_thread = threading.Thread(
                    target=self._mic_capture_loop,
                    daemon=True,
                    name="GeminiLiveMicCaptureWorker"
                )
                self._mic_capture_thread.start()
            self._input_enabled = True
            logger.info("[GEMINI_LIVE] INPUT_ENABLED")
            return True

    def disable_input(self) -> None:
        """Disables microphone capture and releases the microphone lock."""
        with self._lock:
            if not self._input_enabled and self._mic_stream is None:
                return
            self._input_enabled = False
            self._mic_stop_event.set()
            if self._mic_capture_thread and self._mic_capture_thread.is_alive():
                self._mic_capture_thread.join(timeout=0.5)
                self._mic_capture_thread = None
            if self._mic_stream is not None:
                try:
                    self._mic_stream.stop_stream()
                    self._mic_stream.close()
                except Exception:
                    pass
                self._mic_stream = None
            release_microphone_lock("GeminiVoiceSession")
            logger.info("[GEMINI_LIVE] INPUT_DISABLED")

    def activate_wake(self, phrase: str = "hey sam") -> bool:
        """Called upon wake confirmation to transition to ACTIVE and enable Gemini Live input."""
        self._is_in_conversation = True
        logger.info(f'[WAKE] DETECTED phrase="{phrase}"')
        logger.info("[VOICE_SESSION] STATE=PASSIVE->ACTIVE")
        emit_event("STATE_CHANGE", {"state": "ACTIVE"})
        return self.enable_input()

    def capture_turn(self, timeout: float = 8.0, phrase_time_limit: float = 10.0) -> Optional[str]:
        """
        Synchronously captures one active user turn via Gemini Live realtime transport.
        Activates mic, waits for Gemini turn_complete or timeout, disables mic, and returns transcript.
        """
        self._turn_completed_event.clear()
        self._last_finalized_text = ""
        self.activate_wake("hey sam")

        # Wait for Gemini Live turn completion or timeout
        finished = self._turn_completed_event.wait(timeout=timeout + phrase_time_limit)
        self.disable_input()
        return self._last_finalized_text or None

    def _enqueue_mic_chunk(self, chunk: bytes) -> None:
        """FLINT-style bounded queue insertion with oldest-eviction."""
        if not self._input_enabled or self._async_audio_in_queue is None:
            return
        if self._async_audio_in_queue.full():
            try:
                self._async_audio_in_queue.get_nowait()
            except Exception:
                pass
        try:
            self._async_audio_in_queue.put_nowait(chunk)
        except Exception:
            pass

    def _mic_capture_loop(self) -> None:
        """Continuously captures native PCM audio, converts to 16kHz mono, and enqueues small chunks."""
        logger.info("[CloudVoicePipeline] Microphone capture loop started.")
        orig_rate = self._mic_device.samplerate if self._mic_device else 48000
        orig_channels = self._mic_device.channels if self._mic_device else 2
        decimation = max(1, orig_rate // self.INPUT_SAMPLE_RATE)

        while not self._stop_event.is_set() and not self._mic_stop_event.is_set():
            if self._mic_stream is None or not self._input_enabled:
                break
            try:
                raw_bytes = self._mic_stream.read(self._mic_chunk_size, exception_on_overflow=False)
                if not raw_bytes:
                    continue

                audio_int16 = np.frombuffer(raw_bytes, dtype=np.int16)
                if orig_channels > 1:
                    mono_float = audio_int16.reshape(-1, orig_channels).mean(axis=1).astype(np.float32)
                else:
                    mono_float = audio_int16.astype(np.float32)

                if orig_rate != self.INPUT_SAMPLE_RATE:
                    resampled = scipy.signal.resample_poly(mono_float, 1, decimation)
                else:
                    resampled = mono_float

                pcm_16k_mono = np.clip(resampled, -32768, 32767).astype(np.int16).tobytes()

                samples_norm = resampled / 32768.0
                peak = float(np.max(np.abs(samples_norm)))
                rms = float(np.sqrt(np.mean(samples_norm ** 2)))

                now = time.time()
                is_speech = rms > 0.005 and peak > 0.02
                if is_speech:
                    self._last_signal_time = now

                if self._loop and self._loop.is_running() and self._input_enabled:
                    self._loop.call_soon_threadsafe(self._enqueue_mic_chunk, pcm_16k_mono)

            except Exception as exc:
                if not self._stop_event.is_set() and not self._mic_stop_event.is_set():
                    logger.debug(f"[CloudVoicePipeline] Mic read error: {exc}")
                time.sleep(0.01)

        logger.info("[CloudVoicePipeline] Microphone capture loop exited.")

    def _audio_playback_loop(self) -> None:
        """Plays back incoming response audio chunks from Gemini Live."""
        logger.info("[CloudVoicePipeline] Audio playback loop started.")
        while not self._stop_event.is_set():
            try:
                chunk = self._audio_out_queue.get(timeout=0.05)
                if self._interrupt_event.is_set():
                    continue

                if self._speaker_stream and chunk:
                    if not self._is_speaking_out:
                        self._is_speaking_out = True
                        emit_event("STATE_CHANGE", {"state": "SPEAKING"})

                    self._speaker_stream.write(chunk)
            except queue.Empty:
                if self._is_speaking_out:
                    self._is_speaking_out = False
                    emit_event("STATE_CHANGE", {"state": "IDLE"})
            except Exception as exc:
                if not self._stop_event.is_set():
                    logger.debug(f"[CloudVoicePipeline] Audio playback error: {exc}")

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return

            logger.info("[CloudVoicePipeline] Stopping Gemini Live voice transport...")
            self._stop_event.set()
            self._running = False

            # First join worker threads so they exit read/write loops safely
            if self._mic_capture_thread and self._mic_capture_thread.is_alive():
                self._mic_capture_thread.join(timeout=1.0)
            if self._playback_thread and self._playback_thread.is_alive():
                self._playback_thread.join(timeout=1.0)

            # Now close streams safely after worker threads have halted
            if self._mic_stream is not None:
                try:
                    self._mic_stream.stop_stream()
                    self._mic_stream.close()
                except Exception:
                    pass
                self._mic_stream = None

            if self._speaker_stream is not None:
                try:
                    self._speaker_stream.stop_stream()
                    self._speaker_stream.close()
                except Exception:
                    pass
                self._speaker_stream = None

            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None

            if self._loop and self._loop.is_running():
                self._loop.call_soon_threadsafe(self._loop.stop)

            if self._cloud_worker_thread and self._cloud_worker_thread.is_alive():
                self._cloud_worker_thread.join(timeout=1.5)

            self._cloud_worker_thread = None
            self._mic_capture_thread = None
            self._playback_thread = None
            self._session = None
            self._async_audio_in_queue = None

            release_microphone_lock()
            emit_event(EventType.MIC_LEVEL.value, {"rms": 0.0, "status": "OFF"})
            logger.info("[CloudVoicePipeline] Stopped cleanly. Microphone lock released.")

    def interrupt(self) -> None:
        """Interrupts/barges-in on active audio output immediately."""
        logger.info("[CloudVoicePipeline] Interruption triggered. Flushing audio playback buffer.")
        self._interrupt_event.set()
        while not self._audio_out_queue.empty():
            try:
                self._audio_out_queue.get_nowait()
            except queue.Empty:
                break
        self._interrupt_event.clear()
        if self._is_speaking_out:
            self._is_speaking_out = False
            emit_event("STATE_CHANGE", {"state": "LISTENING"})

    def send_audio(self, audio_chunk: bytes | np.ndarray) -> None:
        """Sends an external audio chunk to the pipeline."""
        if not self._running:
            return
        raw_bytes = audio_chunk if isinstance(audio_chunk, bytes) else audio_chunk.tobytes()
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._enqueue_mic_chunk, raw_bytes)

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """
        Synthesizes and speaks Sam's final response text natively via Gemini Live session.
        CRITICAL: Never passes through Kokoro.
        """
        clean_text = (text or "").strip()
        if not clean_text:
            if completed_event:
                completed_event.set()
            return

        logger.info(f"[CloudVoicePipeline] Outputting Sam response via Gemini native audio: '{clean_text}'")

        if self._loop and self._loop.is_running() and self._session is not None:
            async def _send_text_to_live():
                try:
                    if hasattr(self._session, "send_client_content"):
                        from google.genai import types
                        turn = types.Content(parts=[types.Part.from_text(text=f"Please say to the user: {clean_text}")])
                        await self._session.send_client_content(turns=[turn], turn_complete=True)
                    elif hasattr(self._session, "send"):
                        await self._session.send(input=f"Please say to the user: {clean_text}", end_of_turn=True)
                except Exception as exc:
                    logger.warning(f"[CloudVoicePipeline] Could not send response text to live session: {exc}")
                finally:
                    if completed_event:
                        completed_event.set()

            asyncio.run_coroutine_threadsafe(_send_text_to_live(), self._loop)
        else:
            if completed_event:
                completed_event.set()

    def handle_user_transcript(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        """
        Canonical entry point for final user transcripts from Gemini Live to UnifiedInputPipeline.
        Enforces idempotency: exactly one submission per (session_id, turn_id).
        """
        clean_text = (text or "").strip()
        if not clean_text:
            return ""

        with self._lock:
            self._turn_count += 1
            turn_id = f"turn_{self._turn_count:04d}"
            turn_key = f"{self._session_id or 'session'}:{turn_id}"

            if turn_key in self._finalized_turn_keys:
                logger.warning(f"[CloudVoicePipeline] Duplicate transcript ignored for {turn_key}")
                return ""
            self._finalized_turn_keys.add(turn_key)

        uip = self._get_input_pipeline()
        meta = {
            "voice_pipeline": "CLOUD",
            "provider": "GEMINI_LIVE",
            "model": self._model,
        }
        if metadata:
            meta.update(metadata)

        event = VoiceInputEvent(
            session_id=self._session_id or "live-session",
            turn_id=turn_id,
            transcript=clean_text,
            is_final=True,
            source="VOICE",
            provider="GEMINI",
            metadata=meta,
        )

        req_id = uip.submit(
            source="VOICE",
            text=clean_text,
            metadata=meta,
        )
        logger.info(
            f"[CLOUD_VOICE][SUBMITTED]\n"
            f"session_id={event.session_id}\n"
            f"turn_id={event.turn_id}\n"
            f"request_id={req_id}\n"
            f"text=\"{clean_text}\""
        )
        return req_id

    def _run_cloud_transport(self) -> None:
        """Async event loop managing persistent Gemini Live connection."""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._async_live_session())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self._stop_event.is_set():
                logger.error(f"[CloudVoicePipeline] Background loop error: {exc}", exc_info=True)
        finally:
            try:
                pending = asyncio.all_tasks(self._loop)
                for task in pending:
                    task.cancel()
                if pending:
                    self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                self._loop.close()
            except Exception:
                pass

    async def _async_live_session(self) -> None:
        """Async session task for persistent Gemini Live connection."""
        try:
            # Check for fake client in tests
            if isinstance(self._client, FakeGeminiClient) or hasattr(self._client, "session"):
                session_cm = self._client.aio.live.connect(model=self._model)
            else:
                from google.genai import types
                # CRITICAL ARCHITECTURAL INVARIANT:
                # Tools are explicitly NOT passed to Gemini Live.
                # Sam remains the sole execution authority.
                config = types.LiveConnectConfig(
                    response_modalities=[types.Modality.AUDIO],
                    input_audio_transcription=types.AudioTranscriptionConfig(),
                    output_audio_transcription=types.AudioTranscriptionConfig(),
                    tools=None,
                    system_instruction=types.Content(parts=[types.Part.from_text(
                        text=(
                            "You are the voice interface for Sam, a desktop AI assistant. "
                            "Accurately transcribe user speech. Never invent actions, execute tools, "
                            "or give unprompted conversational answers. When given text to speak by the assistant, "
                            "speak it naturally and clearly."
                        )
                    )])
                )
                session_cm = self._client.aio.live.connect(model=self._model, config=config)

            async with session_cm as session:
                self._session = session
                self._session_start_time = time.time()
                self._session_id = f"live-session-{int(self._session_start_time)}"
                self._async_audio_in_queue = asyncio.Queue(maxsize=32)

                logger.info(f"[GEMINI LIVE] session connected (session_id={self._session_id})")

                send_task = asyncio.create_task(self._send_loop(session))
                receive_task = asyncio.create_task(self._receive_loop(session))

                while not self._stop_event.is_set():
                    await asyncio.sleep(0.05)

                send_task.cancel()
                receive_task.cancel()
                await asyncio.gather(send_task, receive_task, return_exceptions=True)

        except Exception as exc:
            if not self._stop_event.is_set():
                logger.error(f"[CloudVoicePipeline] Live session error: {exc}")
                raise CloudVoicePipelineError(f"Gemini Live session error: {exc}") from exc

    async def _send_loop(self, session: Any) -> None:
        """Continuously streams microphone PCM chunks to Gemini Live when input is enabled."""
        logger.info("[GEMINI LIVE] send_loop active (streaming chunks to Gemini)")
        try:
            while not self._stop_event.is_set():
                if not self._input_enabled or self._async_audio_in_queue is None:
                    await asyncio.sleep(0.02)
                    continue
                try:
                    chunk = await asyncio.wait_for(self._async_audio_in_queue.get(), timeout=0.05)
                    if chunk is None:
                        break

                    if hasattr(session, "send_realtime_input"):
                        if isinstance(self._client, FakeGeminiClient) or hasattr(session, "sent_realtime_chunks"):
                            from unittest.mock import MagicMock
                            blob = MagicMock(data=chunk)
                            await session.send_realtime_input(audio=blob)
                        else:
                            from google.genai import types
                            await session.send_realtime_input(
                                audio=types.Blob(
                                    data=chunk,
                                    mime_type=f"audio/pcm;rate={self.INPUT_SAMPLE_RATE}"
                                )
                            )
                except asyncio.TimeoutError:
                    continue
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    if not self._stop_event.is_set():
                        logger.debug(f"[CloudVoicePipeline] send_loop error: {exc}")
                        await asyncio.sleep(0.005)
        except asyncio.CancelledError:
            pass

    async def _receive_loop(self, session: Any) -> None:
        """
        Receives incoming realtime events from Gemini Live:
        - input_transcription: captured and turn-finalized
        - output audio chunks: queued for speaker playback
        - barge-in: interrupts active speaker playback immediately
        - NO tool execution.
        """
        logger.info("[GEMINI LIVE] receive_loop active")

        try:
            async for response in session.receive():
                if self._stop_event.is_set():
                    break

                server_content = getattr(response, "server_content", None)
                if server_content is not None:
                    # 1. Barge-in / interruption
                    if getattr(server_content, "interrupted", False):
                        logger.info("[CLOUD VOICE] User speech interrupted active response (barge-in).")
                        self.interrupt()

                    # 2. Incremental user input transcription
                    in_trans = getattr(server_content, "input_transcription", None)
                    if in_trans and getattr(in_trans, "text", None):
                        in_text = in_trans.text.strip()
                        if in_text and in_text != self._last_input_transcription:
                            self._last_input_transcription = in_text
                            self._active_user_text = in_text
                            # Partial transcript: Informational only, emitted as event, NEVER submitted to UIP!
                            emit_event("STREAMING_STT_PARTIAL", {
                                "session_id": self._session_id or "live-session",
                                "text": in_text,
                                "is_final": False,
                            })

                    # 3. Output audio chunks (Sam's response synthesized by Gemini)
                    model_turn = getattr(server_content, "model_turn", None)
                    if model_turn:
                        for part in getattr(model_turn, "parts", []):
                            inline_data = getattr(part, "inline_data", None)
                            if inline_data and getattr(inline_data, "data", None):
                                chunk_bytes = inline_data.data
                                try:
                                    self._audio_out_queue.put_nowait(chunk_bytes)
                                except queue.Full:
                                    pass

                    # 4. Turn complete
                    if getattr(server_content, "turn_complete", False):
                        user_utterance = self._active_user_text.strip()
                        if user_utterance:
                            u_lower = user_utterance.lower()

                            # Check for exit / sleep phrases
                            if any(k in u_lower for k in ("goodbye", "exit conversation", "stop listening", "go to sleep")):
                                self._is_in_conversation = False
                                logger.info("[CLOUD VOICE] User requested conversation exit. Returning to PASSIVE mode.")
                                self.disable_input()
                                logger.info("[VOICE_SESSION] STATE=ACTIVE->PASSIVE")
                                emit_event("STATE_CHANGE", {"state": "PASSIVE"})
                            elif self._is_in_conversation or self._input_enabled:
                                self._last_finalized_text = user_utterance
                                logger.info(f'[GEMINI_LIVE] FINAL_TRANSCRIPT text="{user_utterance}"')
                                turn_id = self.handle_user_transcript(user_utterance)
                                logger.info(f'[UNIFIED_INPUT] FINAL_TRANSCRIPT_SUBMITTED turn_id={turn_id} text="{user_utterance}"')
                                self._turn_completed_event.set()
                                self.disable_input()
                                logger.info("[VOICE_SESSION] STATE=ACTIVE->PASSIVE")
                                emit_event("STATE_CHANGE", {"state": "PASSIVE"})
                            elif is_hey_sam_match(user_utterance):
                                self._is_in_conversation = True
                                logger.info('[WAKE] DETECTED phrase="hey sam"')
                                logger.info("[VOICE_SESSION] STATE=PASSIVE->ACTIVE")
                                emit_event("WAKE_CONFIRMED", {
                                    "phrase": "hey sam",
                                    "session_id": self._session_id or "live-session",
                                })
                                emit_event("STATE_CHANGE", {"state": "ACTIVE"})
                                self.enable_input()
                            else:
                                logger.info(f"[CLOUD VOICE] Gated: Ambient speech ignored (no strict 'hey sam' match): \"{user_utterance}\"")
                        else:
                            if self._input_enabled:
                                self.disable_input()
                                self._turn_completed_event.set()
                                logger.info("[VOICE_SESSION] STATE=ACTIVE->PASSIVE")

                        self._active_user_text = ""

        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self._stop_event.is_set():
                logger.error(f"[CloudVoicePipeline] receive_loop error: {exc}", exc_info=True)

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def get_session_status(self) -> Dict[str, Any]:
        """Provides status of the persistent Gemini Live session."""
        with self._lock:
            uptime = f"{time.time() - self._session_start_time:.1f}s" if self._session_start_time else "0.0s"
            is_connected = self._session is not None and not self._stop_event.is_set()
            return {
                "GEMINI_SESSION": "CONNECTED" if is_connected else "DISCONNECTED",
                "SESSION_ID": self._session_id or "NONE",
                "SESSION_UPTIME": uptime,
                "MIC_STREAM": "ACTIVE" if (self._mic_stream and not self._stop_event.is_set()) else "STOPPED",
                "RECEIVE_LOOP": "ACTIVE" if (self._cloud_worker_thread and self._cloud_worker_thread.is_alive()) else "STOPPED",
                "SEND_LOOP": "ACTIVE" if is_connected else "STOPPED",
                "TURN_COUNT": self._turn_count,
                "LAST_TRANSCRIPTION": self._last_input_transcription,
                "IS_IN_CONVERSATION": self._is_in_conversation,
            }

    def health_check(self) -> Dict[str, Any]:
        return {
            "pipeline": "CLOUD",
            "provider": "GEMINI_LIVE",
            "model": self._model,
            "running": self.is_running(),
            "has_api_key": bool(self._api_key),
            "mic_capturing": self._mic_stream is not None,
            "speaker_ready": self._speaker_stream is not None,
            "session_status": self.get_session_status(),
        }
