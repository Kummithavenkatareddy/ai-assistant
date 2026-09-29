import io
import time
import threading
import numpy as np
import scipy.signal
from services.audio.pyaudio_compat import pyaudio

from config.settings import WHISPER_MODEL_SIZE
from logs.logger import logger
from services.audio.vad import SileroVADDetector
from services.audio.audio_utils import resample_audio, normalize_audio, trim_silence, convert_to_mono
from services.voice.speak import speak
from core.events import emit_event, increment_audio_frames, set_vad_active
from services.audio.audio_lock import acquire_microphone

last_metrics = {
    "speech_capture_sec": 0.0,
    "whisper_sec": 0.0
}

_whisper_model = None
_whisper_model_lock = threading.Lock()

cancel_listening_event = threading.Event()

def cancel_listening():
    logger.info("[Speech] Set cancel_listening_event")
    cancel_listening_event.set()

def reset_cancel_listening():
    cancel_listening_event.clear()

from providers.stt.stt_provider import get_active_stt_engine

def get_whisper_model():
    """Lazily load the Whisper Model via active STT engine."""
    engine = get_active_stt_engine()
    engine.start()
    return getattr(engine, "_model", None)

def __getattr__(name):
    if name == 'whisper_model':
        return get_whisper_model()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _record_and_transcribe_from_runtime(
    timeout: int,
    phrase_time_limit: int,
    min_silence_ms: int = 800,
    beam_size: int = 5,
    is_quick: bool = False
) -> str:
    """
    Consumes 16kHz mono audio frames from AudioInputRuntime without acquiring physical microphone lock.
    """
    import queue
    import uuid
    from services.audio.audio_input_runtime import get_audio_input_runtime
    from services.voice.voice_session_manager import TurnManager
    from providers.stt.stt_provider import STTRouter

    rt = get_audio_input_runtime()
    frame_q = queue.Queue()
    consumer_id = f"SpeechListener_{uuid.uuid4().hex[:6]}"
    rt.add_consumer(consumer_id, lambda frame, rms: frame_q.put(frame))

    turn_mgr = TurnManager(
        min_silence_ms=min_silence_ms,
        min_speech_duration_ms=250,
        max_turn_duration_sec=float(phrase_time_limit),
    )
    turn_mgr.start_turn()

    speech_chunks = []
    start_time = time.time()
    speech_detected = False

    try:
        emit_event("LISTENING", {"status": "recording"})
        while True:
            if cancel_listening_event.is_set():
                break

            try:
                chunk = frame_q.get(timeout=0.1)
            except queue.Empty:
                if not speech_detected and (time.time() - start_time > timeout):
                    logger.debug(f"[SpeechListener] Runtime timeout: no speech within {timeout}s")
                    break
                continue

            status = turn_mgr.process_chunk(chunk)
            if status in ("SPEAKING", "TURN_COMPLETE"):
                if not speech_detected:
                    speech_detected = True
                    for pre in turn_mgr.get_pre_roll():
                        speech_chunks.append(pre)
                speech_chunks.append(chunk)

            if status == "TURN_COMPLETE":
                logger.debug("[SpeechListener] Turn complete from runtime frames.")
                break

            if not speech_detected and (time.time() - start_time > timeout):
                break
    finally:
        rt.remove_consumer(consumer_id)
        set_vad_active(False)

    if not speech_chunks:
        return ""

    audio_data = np.concatenate(speech_chunks)
    router = STTRouter()
    return router.transcribe(audio_data)


def _record_and_transcribe(
    timeout: int,
    phrase_time_limit: int,
    min_silence_ms: int = 800,
    beam_size: int = 5,
    is_quick: bool = False
) -> str:
    """
    Unified helper to record audio dynamically using VAD, preprocess it,
    transcribe using Whisper, and log confidence.
    """
    if pyaudio is None:
        logger.error("PyAudio is not installed. Speech input is unavailable.")
        return ""

    reset_cancel_listening()
    set_vad_active(True)
    try:
        # Check if AudioInputRuntime already owns the physical microphone stream
        from services.audio.audio_lock import get_current_microphone_owner
        if get_current_microphone_owner() == "AudioInputRuntime":
            logger.info("[SpeechListener] AudioInputRuntime owns microphone. Consuming frames from stream without lock contention.")
            return _record_and_transcribe_from_runtime(
                timeout=timeout,
                phrase_time_limit=phrase_time_limit,
                min_silence_ms=min_silence_ms,
                beam_size=beam_size,
                is_quick=is_quick
            )

        # 300ms Cooldown & Active TTS Guard before acquiring microphone stream
        try:
            from services.tts_service import get_tts_service
            tts_svc = get_tts_service()
            while tts_svc.is_speaking_or_cooldown(0.3):
                if cancel_listening_event.is_set():
                    return ""
                time.sleep(0.05)
        except Exception as exc:
            logger.debug(f"[Speech] TTS active check skipped: {exc}")

        with acquire_microphone("SpeechListener"):
            from services.audio.audio_utils import AudioDeviceManager, validate_audio_device
            p = AudioDeviceManager.get_pyaudio()
            TARGET_RATE = 16000
            FORMAT = pyaudio.paInt16 if pyaudio is not None else 2
            VAD_CHUNK = 512  # 32 ms at 16kHz — required by Silero VAD
            VAD_THRESHOLD = 0.4  # Slightly sensitive to catch beginning of speech

            # Get optimal device with native rate/channels
            try:
                device_meta = AudioDeviceManager.get_input_device(caller="SpeechListener", purpose="speech_recognition")
                input_device_idx = device_meta.device_index
                native_rate = device_meta.samplerate
                native_channels = device_meta.channels
                val_res = validate_audio_device(
                    p,
                    direction="INPUT",
                    device_index=input_device_idx,
                    rate=native_rate,
                    channels=native_channels
                )
                if val_res.get("status") != "VALID":
                    logger.warning(f"[Audio] Device validation warning: {val_res.get('reason')}")
            except Exception as e:
                logger.warning(f"[Audio] Failed to resolve input device info: {e}. Falling back to defaults.")
                input_device_idx = 0
                native_rate = TARGET_RATE
                native_channels = 1

            # Calculate native chunk size to produce ~32ms of audio
            native_rate = max(native_rate, TARGET_RATE)  # safeguard against invalid rates
            NATIVE_CHUNK = max(int(native_rate * 0.032), 512)  # e.g. 48000 * 0.032 = 1536, min 512
            needs_resample = (native_rate != TARGET_RATE)
            needs_stereo_convert = (native_channels >= 2)

            # Pre-roll configuration (in native chunks)
            max_pre_roll = max(int(0.5 * native_rate / NATIVE_CHUNK), 1)
            pre_roll_chunks = []

            logger.debug("Initializing VAD detector...")
            vad = SileroVADDetector(
                threshold=VAD_THRESHOLD,
                sampling_rate=TARGET_RATE,
                min_silence_duration_ms=min_silence_ms,
                speech_pad_ms=400,
                min_speech_duration_ms=600
            )

            try:
                stream = p.open(
                    format=FORMAT,
                    channels=native_channels,
                    rate=native_rate,
                    input=True,
                    input_device_index=input_device_idx,
                    frames_per_buffer=NATIVE_CHUNK
                )
                logger.debug("[Audio] Device Opened")
            except Exception as e:
                logger.error(f"Failed to open audio input stream: {e}")
                speak("Microphone connection failed. Please check your audio settings or permissions.")
                return ""

            logger.debug("Listening...")
            # Emit Speech Recognition Started
            emit_event("LISTENING", {"status": "recording"})
            
            recorded_chunks = []  # stores raw bytes from stream
            speech_started = False
            start_time = time.time()
            speech_start_time = None
            max_amplitude = 0.0
            read_count = 0
            chunk_duration = NATIVE_CHUNK / native_rate  # seconds per read

            def _to_vad_chunk(raw_data: bytes) -> np.ndarray:
                """Convert raw native audio bytes to a 16kHz mono float32 VAD chunk."""
                arr = np.frombuffer(raw_data, dtype=np.int16).astype(np.float32) / 32768.0
                # Stereo to mono
                if needs_stereo_convert and len(arr) % native_channels == 0:
                    arr = arr.reshape(-1, native_channels).mean(axis=1)
                # Resample to 16kHz
                if needs_resample:
                    target_len = int(len(arr) * TARGET_RATE / native_rate)
                    if target_len == 0:
                        return np.zeros(VAD_CHUNK, dtype=np.float32)
                    arr = scipy.signal.resample(arr, target_len).astype(np.float32)
                # Pad or trim to exactly VAD_CHUNK samples
                if len(arr) >= VAD_CHUNK:
                    arr = arr[:VAD_CHUNK]
                else:
                    arr = np.pad(arr, (0, VAD_CHUNK - len(arr)))
                return arr

            try:
                while True:
                    if cancel_listening_event.is_set():
                        logger.info("[Speech] cancel_listening_event is set. Exiting recording loop.")
                        break
                    current_time = time.time()
                    try:
                        data = stream.read(NATIVE_CHUNK, exception_on_overflow=False)
                        read_count += 1
                        # Throttle reads to real-time to prevent non-blocking overflow
                        expected_time = read_count * chunk_duration
                        actual_elapsed = time.time() - start_time
                        if actual_elapsed < expected_time:
                            time.sleep(expected_time - actual_elapsed)
                        logger.debug(f"[Audio] Samples Received: {len(data)} bytes")
                        increment_audio_frames()
                    except Exception as e:
                        logger.warning(f"Audio read warning: {e}")
                        continue

                    # Convert to 16kHz mono for VAD
                    vad_chunk = _to_vad_chunk(data)

                    # Calculate and emit live amplitude
                    peak = float(np.max(np.abs(vad_chunk)))
                    max_amplitude = max(max_amplitude, peak)
                    emit_event("LISTENING", {"amplitude": peak})

                    # Feed to VAD iterator
                    vad_res = vad.process_chunk(vad_chunk)

                    if not speech_started:
                        # Keep rolling pre-roll buffer
                        pre_roll_chunks.append(data)
                        if len(pre_roll_chunks) > max_pre_roll:
                            pre_roll_chunks.pop(0)

                        if vad_res and 'start' in vad_res:
                            # Barge-in check: If speech is currently playing, check audio ownership and barge-in toggle
                            from services.tts_service import get_tts_service
                            tts_svc = get_tts_service()
                            is_speaking = tts_svc.is_speaking_or_queued()
                            barge_in_enabled = tts_svc.is_barge_in_enabled()
                            if is_speaking:
                                if barge_in_enabled:
                                    if peak > 0.18:
                                        logger.debug(
                                            f"[WAKE_DURING_TTS] rms={peak:.5f} speech=true tts_active=true "
                                            f"barge_in_enabled=true barge_in_triggered=true reason=user_speech_above_threshold"
                                        )
                                        logger.debug("[Speech] Barge-in detected! Interrupting active speech playback.")
                                        tts_svc.interrupt(source="barge_in")
                                    else:
                                        logger.debug(
                                            f"[WAKE_DURING_TTS] rms={peak:.5f} speech=true tts_active=true "
                                            f"barge_in_enabled=true barge_in_triggered=false reason=speaker_feedback_ignored"
                                        )
                                        continue
                                else:
                                    logger.debug(
                                        f"[WAKE_DURING_TTS] rms={peak:.5f} speech=true tts_active=true "
                                        f"barge_in_enabled=false barge_in_triggered=false reason=barge_in_disabled"
                                    )
                                    continue

                            logger.debug("[SESSION] User speaking")
                            logger.debug("[VAD] Speech Detected")
                            logger.debug("[Speech] Detected speech start!")
                            import os
                            if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
                                print("\033[96m[VAD]\033[0m\nSpeech started\n")
                            speech_started = True
                            speech_start_time = current_time
                            # Collect pre-roll chunks
                            recorded_chunks.extend(pre_roll_chunks)
                            pre_roll_chunks.clear()
                        else:
                            if current_time - start_time > timeout:
                                logger.debug(f"[Speech] Timeout: No speech detected within {timeout}s.")
                                break
                    else:
                        recorded_chunks.append(data)

                        if vad_res and 'end' in vad_res:
                            segment_duration = current_time - speech_start_time
                            if segment_duration >= 0.5:
                                logger.debug("[Speech] Detected speech end.")
                                import os
                                if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
                                    print("\033[96m[VAD]\033[0m\nSpeech ended\n")
                                break
                            else:
                                logger.debug(f"[Speech] Ignored end signal since segment duration was too short ({segment_duration:.2f}s < 0.5s)")

                        if current_time - speech_start_time > phrase_time_limit:
                            logger.debug(f"[Speech] Reached phrase time limit of {phrase_time_limit}s.")
                            break
            finally:
                if stream is not None:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
    finally:
        set_vad_active(False)

    capture_dur = time.time() - start_time
    last_metrics["speech_capture_sec"] = capture_dur
    logger.debug(f"[Timing] Speech captured: {capture_dur:.2f} sec")

    if not speech_started or len(recorded_chunks) == 0:
        logger.debug(f"[Speech] No speech segment recorded (silence). Max amplitude: {max_amplitude:.6f}")
        return ""


    # Concatenate all recorded chunks and convert to 16kHz mono float32
    full_wav_bytes = b"".join(recorded_chunks)
    audio_data = np.frombuffer(full_wav_bytes, dtype=np.int16).astype(np.float32) / 32768.0

    # Stereo to mono
    if needs_stereo_convert and len(audio_data) % native_channels == 0:
        audio_data = audio_data.reshape(-1, native_channels).mean(axis=1)

    # Resample to 16kHz
    audio_data = resample_audio(audio_data, native_rate, TARGET_RATE)
    # Peak-normalize to amplify weak microphone signals
    audio_data = normalize_audio(audio_data)
    
    # Trim silence to isolate the clean speech utterance
    clean_audio = trim_silence(audio_data, vad.model, TARGET_RATE)

    if len(clean_audio) == 0:
        logger.debug("[Speech] Trimmed audio is empty.")
        return ""

    audio_len_sec = len(clean_audio) / 16000.0
    logger.debug(f"[Speech] Detected {audio_len_sec:.1f}s of speech")

    model = get_whisper_model()
    if model is None:
        logger.error("Whisper model is not available.")
        return ""

    # Transcribe clean audio segment
    try:
        logger.debug("[Timing] Whisper started")
        whisper_start = time.time()
        audio_dur_ms = len(clean_audio) / 16.0
        segments, info = model.transcribe(
            clean_audio,
            language="en",
            temperature=0.0,
            beam_size=beam_size
        )
        segments = list(segments)

        avg_logprob = sum(seg.avg_logprob for seg in segments) / len(segments) if segments else 0.0
        no_speech_prob = sum(seg.no_speech_prob for seg in segments) / len(segments) if segments else 0.0
        transcribed_text = "".join(segment.text for segment in segments).strip()

        # Determine confidence
        if avg_logprob >= -0.4:
            confidence = "high"
        elif avg_logprob >= -0.8:
            confidence = "medium"
        else:
            confidence = "low"

        logger.debug(f"[Whisper] Transcript: \"{transcribed_text}\"")
        import os
        if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
            print(f"\033[92m[WHISPER]\033[0m\n{transcribed_text}\n")
        logger.debug(f"[Confidence] {confidence} (avg_logprob: {avg_logprob:.2f}, no_speech_prob: {no_speech_prob:.2f})")

        # Retry with extended (untrimmed) buffer ONLY if output is genuinely empty or borderline
        if not transcribed_text and audio_len_sec >= 0.6:
            logger.warning("[Speech] Empty transcription on valid audio duration. Retrying with extended buffer.")
            
            segments_retry, _ = model.transcribe(
                audio_data,
                language="en",
                temperature=0.0,
                beam_size=beam_size
            )
            segments_retry = list(segments_retry)

            avg_logprob_retry = sum(seg.avg_logprob for seg in segments_retry) / len(segments_retry) if segments_retry else 0.0
            no_speech_prob_retry = sum(seg.no_speech_prob for seg in segments_retry) / len(segments_retry) if segments_retry else 0.0
            transcribed_text_retry = "".join(segment.text for segment in segments_retry).strip()

            if avg_logprob_retry >= -0.4:
                confidence_retry = "high"
            elif avg_logprob_retry >= -0.8:
                confidence_retry = "medium"
            else:
                confidence_retry = "low"

            logger.debug(f"[Whisper Retry] Transcript: \"{transcribed_text_retry}\"")

            if transcribed_text_retry and no_speech_prob_retry <= 0.6 and confidence_retry != "low":
                logger.debug("[Speech] Retry succeeded with extended buffer.")
                transcribed_text = transcribed_text_retry
                avg_logprob = avg_logprob_retry
                confidence = confidence_retry

        whisper_dur = time.time() - whisper_start
        rtf = whisper_dur / (audio_dur_ms / 1000.0) if audio_dur_ms > 0 else 0.0
        last_metrics["whisper_sec"] = whisper_dur
        last_metrics["confidence"] = confidence.upper()
        last_metrics["transcript"] = transcribed_text
        logger.debug(f"[Timing] Whisper completed: {whisper_dur:.2f} sec")
        try:
            from config.settings import get_stt_provider
            stt_prov = get_stt_provider()
        except Exception:
            stt_prov = "FASTER_WHISPER"

        logger.debug(
            f"[STT]\n"
            f"provider={stt_prov}\n"
            f"model={WHISPER_MODEL_SIZE}\n"
            f"audio_duration_ms={audio_dur_ms:.1f}\n"
            f"inference_ms={whisper_dur*1000:.1f}\n"
            f"rtf={rtf:.2f}\n"
            f"confidence={confidence.upper()}"
        )

        from pipelines.voice.quality_gate import TranscriptQualityGate
        is_valid, reason = TranscriptQualityGate.evaluate(
            transcribed_text,
            confidence=confidence,
            no_speech_prob=no_speech_prob,
            avg_logprob=avg_logprob
        )
        if not is_valid:
            logger.debug(f"[Speech] Discarded transcript via Quality Gate: {reason}")
            return ""

        # Post-process for quick confirmations
        if is_quick:
            transcribed_text = transcribed_text.lower()

        return transcribed_text

    except Exception as e:
        logger.error(f"Whisper transcription error: {e}")
        return ""

def listen() -> str:
    """Listens to the microphone and transcribes speech using faster-whisper."""
    return _record_and_transcribe(
        timeout=5,
        phrase_time_limit=10,
        min_silence_ms=600,
        beam_size=1,
        is_quick=False
    )

def listen_quick(timeout: int = 4, phrase_time_limit: int = 4) -> str:
    """
    Short-timeout listen for brief responses such as 'yes' or 'no'.
    """
    return _record_and_transcribe(
        timeout=timeout,
        phrase_time_limit=phrase_time_limit,
        min_silence_ms=400,  # Shorter pause for quick answers
        beam_size=1,         # Faster search
        is_quick=True
    )

def get_last_stt_confidence() -> str:
    """Retrieve the STT confidence rating ('HIGH', 'MEDIUM', 'LOW')."""
    return last_metrics.get("confidence", "HIGH")
