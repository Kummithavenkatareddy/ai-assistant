import io
import time
import numpy as np
try:
    import pyaudio
except ImportError:
    pyaudio = None

from config.settings import WHISPER_MODEL_SIZE
from faster_whisper import WhisperModel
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

logger.info("Initializing Speech Recognition and Whisper Model...")
# Load whisper model
try:
    whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
except Exception as e:
    logger.error(f"Failed to load Whisper model: {e}")
    whisper_model = None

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

    set_vad_active(True)
    try:
        with acquire_microphone("SpeechListener"):
            p = pyaudio.PyAudio()
            RATE = 16000
            CHANNELS = 1
            FORMAT = pyaudio.paInt16
            CHUNK_SIZE = 512  # 32 ms at 16kHz
            VAD_THRESHOLD = 0.4  # Slightly sensitive to catch beginning of speech

            # Pre-roll configuration
            # 0.5s pre-roll is 0.5 * 16000 = 8000 samples, which is ~16 chunks of 512
            max_pre_roll = int(0.5 * RATE / CHUNK_SIZE)
            pre_roll_chunks = []

            logger.info("Initializing VAD detector...")
            vad = SileroVADDetector(
                threshold=VAD_THRESHOLD,
                sampling_rate=RATE,
                min_silence_duration_ms=min_silence_ms,
                speech_pad_ms=400,
                min_speech_duration_ms=250
            )

            try:
                device_info = p.get_default_input_device_info()
                logger.info(f"[Audio] Selected input device: {device_info.get('name')} (Index: {device_info.get('index')})")
            except Exception as e:
                logger.warning(f"[Audio] Failed to get default input device info: {e}")

            try:
                stream = p.open(
                    format=FORMAT,
                    channels=CHANNELS,
                    rate=RATE,
                    input=True,
                    frames_per_buffer=CHUNK_SIZE
                )
                logger.info("[Audio] Device Opened")
            except Exception as e:
                logger.error(f"Failed to open audio input stream: {e}")
                speak("Microphone connection failed. Please check your audio settings or permissions.")
                return ""

            logger.info("Listening...")
            # Emit Speech Recognition Started
            emit_event("LISTENING", {"status": "recording"})
            
            recorded_chunks = []
            speech_started = False
            start_time = time.time()
            speech_start_time = None
            max_amplitude = 0.0

            try:
                while True:
                    current_time = time.time()
                    try:
                        data = stream.read(CHUNK_SIZE, exception_on_overflow=False)
                        logger.debug(f"[Audio] Samples Received: {len(data)} bytes")
                        increment_audio_frames()
                    except Exception as e:
                        logger.warning(f"Audio read warning: {e}")
                        continue

                    chunk_int16 = np.frombuffer(data, dtype=np.int16)
                    chunk_float32 = chunk_int16.astype(np.float32) / 32768.0

                    # Calculate and emit live amplitude
                    peak = float(np.max(np.abs(chunk_float32)))
                    max_amplitude = max(max_amplitude, peak)
                    emit_event("LISTENING", {"amplitude": peak})

                    # Feed to VAD iterator
                    vad_res = vad.process_chunk(chunk_float32)

                    if not speech_started:
                        # Keep rolling pre-roll buffer
                        pre_roll_chunks.append(data)
                        if len(pre_roll_chunks) > max_pre_roll:
                            pre_roll_chunks.pop(0)

                        if vad_res and 'start' in vad_res:
                            logger.info("[VAD] Speech Detected")
                            logger.info("[Speech] Detected speech start!")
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
                            logger.info("[Speech] Detected speech end.")
                            break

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
        logger.info(f"[Speech] No speech segment recorded. Max amplitude: {max_amplitude:.6f}")
        if max_amplitude < 0.001:
            speak("I didn't hear any audio. Is your microphone muted?")
        return ""

    # Concatenate all recorded chunks
    full_wav_bytes = b"".join(recorded_chunks)
    audio_data = np.frombuffer(full_wav_bytes, dtype=np.int16).astype(np.float32) / 32768.0

    # Apply preprocessing utilities
    audio_data = convert_to_mono(audio_data)
    audio_data = resample_audio(audio_data, RATE, 16000)
    audio_data = normalize_audio(audio_data)
    
    # Trim silence to isolate the clean speech utterance
    clean_audio = trim_silence(audio_data, vad.model, 16000)

    if len(clean_audio) == 0:
        logger.info("[Speech] Trimmed audio is empty.")
        return ""

    audio_len_sec = len(clean_audio) / 16000.0
    logger.info(f"[Speech] Detected {audio_len_sec:.1f}s of speech")

    if whisper_model is None:
        logger.error("Whisper model is not available.")
        return ""

    # Transcribe clean audio segment
    try:
        logger.info("[Timing] Whisper started")
        whisper_start = time.time()
        segments, info = whisper_model.transcribe(clean_audio, beam_size=beam_size)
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
        logger.info(f"[Confidence] {confidence} (avg_logprob: {avg_logprob:.2f}, no_speech_prob: {no_speech_prob:.2f})")

        # Retry with extended (untrimmed) buffer if confidence is low, or output is empty
        if not transcribed_text or no_speech_prob > 0.6 or confidence == "low":
            logger.warning("[Speech] Low confidence or empty transcription. Retrying with extended buffer.")
            
            # The untrimmed audio_data already contains pre-roll and extra tail silence
            segments_retry, _ = whisper_model.transcribe(audio_data, beam_size=beam_size)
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
        logger.info(f"[Timing] Whisper completed: {whisper_dur:.2f} sec")

        if not transcribed_text or confidence == "low":
            logger.info("[Speech] Empty or low-confidence transcription.")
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
