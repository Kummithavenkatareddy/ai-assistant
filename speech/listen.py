import io
import time
import threading
import numpy as np
import scipy.signal
try:
    import pyaudio
except ImportError:
    pyaudio = None

from config.settings import WHISPER_MODEL_SIZE
from logs.logger import logger
from speech.vad import SileroVADDetector
from speech.audio_utils import resample_audio, normalize_audio, trim_silence, convert_to_mono
from speech.speak import speak
from ws.events import emit_event, increment_audio_frames, set_vad_active
from speech.audio_lock import acquire_microphone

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

def get_whisper_model():
    """Lazily load the Whisper Model to prevent blocking application startup."""
    global _whisper_model
    if _whisper_model is None:
        with _whisper_model_lock:
            if _whisper_model is None:
                logger.info("Initializing Speech Recognition and Whisper Model...")
                try:
                    from faster_whisper import WhisperModel
                    _whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
                except Exception as e:
                    logger.error(f"Failed to load Whisper model: {e}")
                    _whisper_model = None
    return _whisper_model

def __getattr__(name):
    if name == 'whisper_model':
        return get_whisper_model()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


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
            p = pyaudio.PyAudio()
            TARGET_RATE = 16000
            FORMAT = pyaudio.paInt16
            VAD_CHUNK = 512  # 32 ms at 16kHz — required by Silero VAD
            VAD_THRESHOLD = 0.4  # Slightly sensitive to catch beginning of speech

            # Get optimal device with native rate/channels
            try:
                from speech.audio_utils import get_best_input_device_index
                device_meta = get_best_input_device_index(p)
                input_device_idx = device_meta["index"]
                native_rate = device_meta["native_rate"]
                native_channels = device_meta["native_channels"]
                device_info = p.get_device_info_by_index(input_device_idx)
                logger.info(f"[Audio] Selected input device: {device_info.get('name')} (Index: {input_device_idx}, Rate: {native_rate}Hz, Ch: {native_channels})")
            except Exception as e:
                logger.warning(f"[Audio] Failed to get selected input device info: {e}. Falling back to defaults.")
                input_device_idx = None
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

            logger.info("Initializing VAD detector...")
            vad = SileroVADDetector(
                threshold=VAD_THRESHOLD,
                sampling_rate=TARGET_RATE,
                min_silence_duration_ms=min_silence_ms,
                speech_pad_ms=400,
                min_speech_duration_ms=250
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
                logger.info("[Audio] Device Opened")
            except Exception as e:
                logger.error(f"Failed to open audio input stream: {e}")
                speak("Microphone connection failed. Please check your audio settings or permissions.")
                return ""

            logger.info("Listening...")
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
                            # Barge-in check: If speech is currently playing, check peak volume to differentiate feedback
                            from speech.speech_worker import get_speech_worker
                            is_speaking = get_speech_worker().is_speaking_or_queued()
                            if is_speaking:
                                if peak > 0.08:
                                    logger.info("[Speech] Barge-in detected! Interrupting active speech playback.")
                                    get_speech_worker().interrupt()
                                else:
                                    # Quiet feedback noise, ignore VAD trigger
                                    continue

                            logger.info("[SESSION] User speaking")
                            logger.info("[VAD] Speech Detected")
                            logger.info("[Speech] Detected speech start!")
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
                                logger.info(f"[Speech] Timeout: No speech detected within {timeout}s.")
                                break
                    else:
                        recorded_chunks.append(data)

                        if vad_res and 'end' in vad_res:
                            segment_duration = current_time - speech_start_time
                            if segment_duration >= 0.5:
                                logger.info("[Speech] Detected speech end.")
                                import os
                                if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
                                    print("\033[96m[VAD]\033[0m\nSpeech ended\n")
                                break
                            else:
                                logger.info(f"[Speech] Ignored end signal since segment duration was too short ({segment_duration:.2f}s < 0.5s)")

                        if current_time - speech_start_time > phrase_time_limit:
                            logger.info(f"[Speech] Reached phrase time limit of {phrase_time_limit}s.")
                            break
            finally:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
                p.terminate()
    finally:
        set_vad_active(False)

    capture_dur = time.time() - start_time
    last_metrics["speech_capture_sec"] = capture_dur
    logger.info(f"[Timing] Speech captured: {capture_dur:.2f} sec")

    if not speech_started or len(recorded_chunks) == 0:
        logger.info(f"[Speech] No speech segment recorded (silence). Max amplitude: {max_amplitude:.6f}")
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
        logger.info("[Speech] Trimmed audio is empty.")
        return ""

    audio_len_sec = len(clean_audio) / 16000.0
    logger.info(f"[Speech] Detected {audio_len_sec:.1f}s of speech")

    model = get_whisper_model()
    if model is None:
        logger.error("Whisper model is not available.")
        return ""

    # Transcribe clean audio segment
    try:
        logger.info("[Timing] Whisper started")
        whisper_start = time.time()
        segments, info = model.transcribe(clean_audio, beam_size=beam_size)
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

        logger.info(f"[Whisper] Transcript: \"{transcribed_text}\"")
        import os
        if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
            print(f"\033[92m[WHISPER]\033[0m\n{transcribed_text}\n")
        logger.info(f"[Confidence] {confidence} (avg_logprob: {avg_logprob:.2f}, no_speech_prob: {no_speech_prob:.2f})")

        # Retry with extended (untrimmed) buffer if confidence is low, or output is empty
        if not transcribed_text or no_speech_prob > 0.6 or confidence == "low":
            logger.warning("[Speech] Low confidence or empty transcription. Retrying with extended buffer.")
            
            # The untrimmed audio_data already contains pre-roll and extra tail silence
            segments_retry, _ = model.transcribe(audio_data, beam_size=beam_size)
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

            logger.info(f"[Whisper Retry] Transcript: \"{transcribed_text_retry}\"")
            logger.info(f"[Confidence Retry] {confidence_retry} (avg_logprob: {avg_logprob_retry:.2f}, no_speech_prob: {no_speech_prob_retry:.2f})")

            # Update if the retry actually succeeded and got good confidence
            if transcribed_text_retry and no_speech_prob_retry <= 0.6 and confidence_retry != "low":
                logger.info("[Speech] Retry succeeded with extended buffer.")
                transcribed_text = transcribed_text_retry
                avg_logprob = avg_logprob_retry
                confidence = confidence_retry
            else:
                logger.warning("[Speech] Retry did not yield high-quality transcription.")

        whisper_dur = time.time() - whisper_start
        last_metrics["whisper_sec"] = whisper_dur
        last_metrics["confidence"] = confidence.upper()
        last_metrics["transcript"] = transcribed_text
        logger.info(f"[Timing] Whisper completed: {whisper_dur:.2f} sec")
        logger.info(
            f"[STT]\n"
            f"transcript='{transcribed_text}'\n"
            f"confidence={confidence.upper()}"
        )

        from speech.transcript_quality_gate import TranscriptQualityGate
        is_valid, reason = TranscriptQualityGate.evaluate(
            transcribed_text,
            confidence=confidence,
            no_speech_prob=no_speech_prob,
            avg_logprob=avg_logprob
        )
        if not is_valid:
            logger.info(f"[Speech] Discarded transcript via Quality Gate: {reason}")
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
        timeout=7,
        phrase_time_limit=15,
        min_silence_ms=800,
        beam_size=5,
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
