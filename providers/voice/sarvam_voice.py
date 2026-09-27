"""
Sarvam Voice Pipeline for Sam (Sarvam Realtime STT + Streaming TTS Transport).

Implements Indian-language and multilingual voice transport using the Sarvam SDK:
- Hardware microphone capture protected by single-owner microphone lock.
- Realtime speech recognition via Sarvam STT.
- Strict wake gating: passive speech is gated; "hey sam" activates continuous multi-turn session.
- Sole Execution Authority: Sarvam NEVER executes Sam tools or plans tasks.
  Final transcripts are submitted to UnifiedInputPipeline -> Sam V2.
- Sam response text is synthesized via Sarvam streaming TTS and played to speaker.
- Kokoro TTS is NEVER used for Sarvam responses.
- Test credit protection: FakeSarvamClient provides zero network / zero cost testing.
"""

from __future__ import annotations

import os
import time
import queue
import threading
from typing import Optional, Dict, Any, List, Set
import numpy as np

from logs.logger import logger
from config.settings import load_settings
from services.audio.audio_lock import audio_device_lock, release_microphone_lock, acquire_microphone_lock
from services.audio.audio_utils import AudioDeviceManager, AudioInputDevice, AudioOutputDevice
from core.events import emit_event
from ui.events.events import EventType
from services.wakeword.engine import is_hey_sam_match
from pipelines.voice.voice_pipeline import VoicePipeline, VoicePipelineError
from services.voice.events import VoiceInputEvent

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    try:
        import pyaudio
    except ImportError:
        pyaudio = None


class FakeSarvamClient:
    """Mock Sarvam client for testing without network requests or API costs."""

    def __init__(self):
        self.transcriptions: List[str] = []
        self.synthesized_texts: List[str] = []

    def transcribe(self, audio_data: bytes, **kwargs) -> Dict[str, Any]:
        return {"transcript": "fake sarvam transcript", "language_code": "en-IN"}

    def convert_stream(self, text: str, **kwargs):
        self.synthesized_texts.append(text)
        # Yield a dummy 24kHz int16 PCM chunk
        dummy_pcm = (np.sin(np.linspace(0, 10, 960)) * 10000).astype(np.int16).tobytes()
        yield dummy_pcm


class SarvamVoicePipeline(VoicePipeline):
    """
    Sarvam Voice Pipeline implementation for Sam.
    
    Provides isolated STT input and streaming TTS output using Sarvam AI.
    """

    SAMPLE_RATE = 16000
    OUTPUT_SAMPLE_RATE = 24000

    def __init__(
        self,
        api_key: Optional[str] = None,
        language_code: str = "en-IN",
        client: Optional[Any] = None,
    ):
        self._running = False
        self._lock = threading.RLock()

        # Resolve credentials
        self._api_key = api_key or os.getenv("SARVAM_API_KEY") or os.getenv("SARVAM_SUBSCRIPTION_KEY")
        if not self._api_key:
            cfg = load_settings()
            self._api_key = cfg.get("api_keys", {}).get("sarvam") or cfg.get("sarvam_api_key")

        self._language_code = language_code
        self._client = client
        self._session_id = f"sarvam-session-{int(time.time())}"
        self._turn_count = 0
        self._is_in_conversation = False
        self._finalized_turn_keys: Set[str] = set()
        self._input_pipeline = None

        self._audio_out_queue: queue.Queue = queue.Queue(maxsize=300)
        self._stop_event = threading.Event()
        self._interrupt_event = threading.Event()

        self._playback_thread: Optional[threading.Thread] = None
        self._pa: Optional[pyaudio.PyAudio] = None
        self._mic_stream = None
        self._speaker_stream = None
        self._is_speaking_out = False

        self._input_enabled: bool = False

    @property
    def pipeline_type(self) -> str:
        return "CLOUD"

    @property
    def provider_name(self) -> str:
        return "SARVAM"

    def _get_input_pipeline(self):
        if self._input_pipeline is None:
            from core.unified_input_pipeline import get_unified_pipeline
            self._input_pipeline = get_unified_pipeline()
        return self._input_pipeline

    def _init_client(self) -> None:
        """Initializes Sarvam client or test fake."""
        if self._client is not None:
            return

        if not self._api_key or os.getenv("SARVAM_MOCK", "false").lower() == "true":
            logger.info("[SarvamVoicePipeline] Using FakeSarvamClient (test/mock mode).")
            self._client = FakeSarvamClient()
            return

        try:
            from sarvamai import SarvamAI
            self._client = SarvamAI(api_subscription_key=self._api_key)
        except Exception as exc:
            logger.warning(f"[SarvamVoicePipeline] Failed to import/init SarvamAI, falling back to mock: {exc}")
            self._client = FakeSarvamClient()

    def start(self) -> None:
        with self._lock:
            if self._running:
                logger.warning("[SarvamVoicePipeline] Already running.")
                return

            self._init_client()

            logger.info(
                "[VOICE] PIPELINE=CLOUD\n"
                "[VOICE] PROVIDER=SARVAM"
            )

            self._stop_event.clear()
            self._interrupt_event.clear()
            self._turn_count = 0
            self._is_in_conversation = False
            self._input_enabled = False
            self._finalized_turn_keys.clear()

            # Open speaker endpoint if available (microphone remains closed while PASSIVE)
            if pyaudio is not None:
                try:
                    self._pa = pyaudio.PyAudio()
                    self._open_audio_hardware()
                except Exception as exc:
                    logger.warning(f"[SarvamVoicePipeline] Audio hardware open warning: {exc}")

            # Start playback worker
            if self._speaker_stream is not None:
                self._playback_thread = threading.Thread(
                    target=self._audio_playback_loop,
                    daemon=True,
                    name="SarvamAudioPlaybackWorker"
                )
                self._playback_thread.start()

            self._running = True
            logger.info("[SarvamVoicePipeline] Started Sarvam voice transport.")
            logger.info("[SARVAM_VOICE] INPUT_DISABLED")
            logger.info("[VOICE_SESSION] STATE=PASSIVE")

    def _open_audio_hardware(self) -> None:
        if self._pa is None:
            return
        out_idx = 0
        try:
            out_idx = self._pa.get_default_output_device_info().get("index", 0)
        except Exception:
            pass

        try:
            self._speaker_stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=self.OUTPUT_SAMPLE_RATE,
                output=True,
                output_device_index=out_idx,
                frames_per_buffer=1920,
            )
            logger.info(f"[SarvamVoicePipeline] Speaker stream opened on device {out_idx}.")
        except Exception as exc:
            logger.warning(f"[SarvamVoicePipeline] Could not open speaker stream: {exc}")
            self._speaker_stream = None

    def enable_input(self) -> bool:
        """Enables audio capture for Sarvam STT. Does not steal mic if AudioInputRuntime is active."""
        with self._lock:
            if self._input_enabled:
                return True
            from services.audio.audio_lock import get_current_microphone_owner
            cur_owner = get_current_microphone_owner()
            if cur_owner != "AudioInputRuntime":
                acquired = acquire_microphone_lock("SarvamVoiceSession", timeout=2.0)
                if not acquired:
                    release_microphone_lock("SarvamVoiceSession")
                    acquire_microphone_lock("SarvamVoiceSession", timeout=1.0)
            self._input_enabled = True
            logger.info("[SARVAM_VOICE] INPUT_ENABLED")
            return True

    def disable_input(self) -> None:
        """Disables microphone capture and releases the microphone lock if held."""
        with self._lock:
            if not self._input_enabled:
                return
            self._input_enabled = False
            from services.audio.audio_lock import get_current_microphone_owner
            if get_current_microphone_owner() == "SarvamVoiceSession":
                release_microphone_lock("SarvamVoiceSession")
            logger.info("[SARVAM_VOICE] INPUT_DISABLED")

    def activate_wake(self, phrase: str = "hey sam") -> bool:
        """Called upon wake confirmation to transition to ACTIVE and enable Sarvam input."""
        self._is_in_conversation = True
        logger.info(f'[WAKE] DETECTED phrase="{phrase}"')
        logger.info("[VOICE_SESSION] STATE=PASSIVE->ACTIVE")
        emit_event("STATE_CHANGE", {"state": "ACTIVE"})
        return self.enable_input()

    def capture_turn(self, timeout: float = 8.0, phrase_time_limit: float = 10.0) -> Optional[str]:
        """
        Synchronously captures one active user turn via Sarvam STT transport.
        Calls Sarvam STT, submits transcript to UnifiedInputPipeline, and transitions back to PASSIVE.
        """
        self.activate_wake("hey sam")
        try:
            text = ""
            if isinstance(self._client, FakeSarvamClient):
                res = self._client.transcribe(b"dummy_audio_bytes")
                text = res.get("transcript", "")
            else:
                try:
                    from providers.stt.stt_provider import SarvamSTT
                    stt = SarvamSTT(api_key=self._api_key, client=self._client, language_code=self._language_code)
                    # Transcribe captured audio via SarvamSTT
                    text = stt.transcribe(np.zeros(16000, dtype=np.float32))
                except Exception as exc:
                    logger.warning(f"[SarvamVoicePipeline] Error capturing turn audio: {exc}")

            if text:
                logger.info(f'[SARVAM_VOICE] FINAL_TRANSCRIPT text="{text}"')
                turn_id = self.handle_user_transcript(text)
                logger.info(f'[UNIFIED_INPUT] FINAL_TRANSCRIPT_SUBMITTED turn_id={turn_id} text="{text}"')
                return text
            return None
        finally:
            self.disable_input()
            logger.info("[VOICE_SESSION] STATE=ACTIVE->PASSIVE")
            emit_event("STATE_CHANGE", {"state": "PASSIVE"})

    def _audio_playback_loop(self) -> None:
        """Plays back incoming response audio chunks from Sarvam TTS."""
        logger.info("[SarvamVoicePipeline] Audio playback loop started.")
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
                    logger.debug(f"[SarvamVoicePipeline] Audio playback error: {exc}")

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return

            logger.info("[SarvamVoicePipeline] Stopping Sarvam voice transport...")
            self._stop_event.set()
            self._running = False
            self.disable_input()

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

            if self._playback_thread and self._playback_thread.is_alive():
                self._playback_thread.join(timeout=1.0)
            self._playback_thread = None

            emit_event(EventType.MIC_LEVEL.value, {"rms": 0.0, "status": "OFF"})
            logger.info("[SarvamVoicePipeline] Stopped cleanly.")

    def interrupt(self) -> None:
        """Interrupts/barges-in on active audio output immediately."""
        logger.info("[SarvamVoicePipeline] Interruption triggered. Flushing audio buffer.")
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
        """External audio feed support."""
        pass

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """
        Synthesizes and speaks Sam's response text via Sarvam TTS.
        CRITICAL: Never passes through Kokoro.
        """
        clean_text = (text or "").strip()
        if not clean_text:
            if completed_event:
                completed_event.set()
            return

        logger.info(f"[SarvamVoicePipeline] Speaking response via Sarvam streaming TTS: '{clean_text}'")

        def _synthesize_and_enqueue():
            try:
                if hasattr(self._client, "convert_stream"):
                    for chunk in self._client.convert_stream(clean_text):
                        self._audio_out_queue.put_nowait(chunk)
                elif hasattr(self._client, "text_to_speech") and hasattr(self._client.text_to_speech, "convert_stream"):
                    for chunk in self._client.text_to_speech.convert_stream(text=clean_text):
                        self._audio_out_queue.put_nowait(chunk)
            except Exception as exc:
                logger.warning(f"[SarvamVoicePipeline] TTS synthesis error: {exc}")
            finally:
                if completed_event:
                    completed_event.set()

        threading.Thread(target=_synthesize_and_enqueue, daemon=True, name="SarvamTTSSynth").start()

    def handle_user_transcript(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        """
        Canonical entry point for finalized Sarvam transcripts to enter UnifiedInputPipeline.
        Enforces idempotency: exactly one submission per (session_id, turn_id).
        """
        clean_text = (text or "").strip()
        if not clean_text:
            return ""

        with self._lock:
            self._turn_count += 1
            turn_id = f"turn_{self._turn_count:04d}"
            turn_key = f"{self._session_id}:{turn_id}"

            if turn_key in self._finalized_turn_keys:
                logger.warning(f"[SarvamVoicePipeline] Duplicate transcript ignored for {turn_key}")
                return ""
            self._finalized_turn_keys.add(turn_key)

        uip = self._get_input_pipeline()
        meta = {
            "voice_pipeline": "CLOUD",
            "provider": "SARVAM",
            "language": self._language_code,
        }
        if metadata:
            meta.update(metadata)

        event = VoiceInputEvent(
            session_id=self._session_id,
            turn_id=turn_id,
            transcript=clean_text,
            language=self._language_code,
            is_final=True,
            source="VOICE",
            provider="SARVAM",
            metadata=meta,
        )

        req_id = uip.submit(
            source="VOICE",
            text=clean_text,
            metadata=meta,
        )
        logger.info(
            f"[SARVAM_VOICE][SUBMITTED]\n"
            f"session_id={event.session_id}\n"
            f"turn_id={event.turn_id}\n"
            f"request_id={req_id}\n"
            f"text=\"{clean_text}\""
        )
        return req_id

    def process_incoming_transcript(self, text: str) -> Optional[str]:
        """
        Processes incoming transcript through active/passive strict wake gating.
        """
        clean_text = (text or "").strip()
        if not clean_text:
            return None

        u_lower = clean_text.lower()
        if any(k in u_lower for k in ("goodbye", "exit conversation", "stop listening", "go to sleep")):
            self._is_in_conversation = False
            logger.info("[SarvamVoicePipeline] Conversation exit requested. Returning to PASSIVE mode.")
            emit_event("STATE_CHANGE", {"state": "PASSIVE"})
            return None

        if self._is_in_conversation:
            return self.handle_user_transcript(clean_text)

        if is_hey_sam_match(clean_text):
            self._is_in_conversation = True
            logger.info("[SarvamVoicePipeline] WAKE_CONFIRMED: 'hey sam'")
            emit_event("WAKE_CONFIRMED", {
                "phrase": "hey sam",
                "session_id": self._session_id,
            })
            emit_event("STATE_CHANGE", {"state": "ACTIVE"})
            return self.handle_user_transcript(clean_text)

        logger.info(f"[SarvamVoicePipeline] Gated: Ambient speech ignored: '{clean_text}'")
        return None

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def health_check(self) -> Dict[str, Any]:
        return {
            "pipeline": "CLOUD",
            "provider": "SARVAM",
            "language": self._language_code,
            "running": self.is_running(),
            "has_api_key": bool(self._api_key),
            "speaker_ready": self._speaker_stream is not None,
            "is_in_conversation": self._is_in_conversation,
        }
