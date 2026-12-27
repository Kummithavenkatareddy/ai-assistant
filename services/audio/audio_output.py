"""
Audio Output implementation for Sam Voice Runtime.

Pinned to verified physical Realtek speaker with complete lifecycle logging.
"""

import os
import time
import threading
from typing import Optional, Tuple
import numpy as np
from logs.logger import logger
from interaction.voice.runtime_state import AudioDeviceStatus

from services.audio.pyaudio_compat import pyaudio

PLAYBACK_SAFETY_MARGIN_SECONDS = 0.08


def minimum_playback_lifetime_seconds(frames: int, sample_rate: int, safety_margin: float = PLAYBACK_SAFETY_MARGIN_SECONDS) -> float:
    """Return the minimum stream lifetime required for a PCM buffer."""
    if frames < 0 or sample_rate <= 0 or safety_margin < 0:
        raise ValueError("frames, sample_rate, and safety_margin must be non-negative; sample_rate must be positive")
    return (frames / float(sample_rate)) + safety_margin


def _resample_to_production_rate(pcm, sample_rate: int, channels: int, correlation: str, target_rate: int = 48000):
    target_rate = int(target_rate or 48000)
    if sample_rate == target_rate:
        return pcm, sample_rate
    try:
        from math import gcd
        from scipy.signal import resample_poly

        values = np.frombuffer(pcm, dtype=np.int16) if isinstance(pcm, bytes) else np.asarray(pcm)
        input_dtype = values.dtype
        if values.ndim == 1:
            if channels == 1:
                values = values.reshape(-1, 1)
            elif channels == 2:
                values = np.column_stack((values, values))
            else:
                values = np.repeat(values[:, None], channels, axis=1)
        if values.ndim != 2 or values.shape[1] != channels:
            raise ValueError(f"expected {channels} channels, got shape {values.shape}")

        if np.issubdtype(input_dtype, np.integer):
            working = values.astype(np.float32) / 32767.0
        else:
            working = values.astype(np.float32)
        divisor = gcd(target_rate, sample_rate)
        resampled = resample_poly(working, target_rate // divisor, sample_rate // divisor, axis=0)
        if np.issubdtype(input_dtype, np.integer):
            converted = np.clip(np.rint(resampled * 32767.0), -32768, 32767).astype(np.int16)
        else:
            converted = resampled.astype(np.float32)
        input_dur = values.shape[0] / float(sample_rate)
        output_dur = converted.shape[0] / float(target_rate)
        ratio = output_dur / input_dur if input_dur > 0 else 1.0
        logger.debug(
            f"[AUDIO][RESAMPLE]\ninput_sample_rate={sample_rate}\noutput_sample_rate={target_rate}\n"
            f"input_channels={channels}\noutput_channels={converted.shape[1]}\n"
            f"input_frames={values.shape[0]}\noutput_frames={converted.shape[0]}\n"
            f"input_duration_s={input_dur:.4f}\noutput_duration_s={output_dur:.4f}\n"
            f"duration_ratio={ratio:.4f}"
        )
        return converted, target_rate
    except Exception as exc:
        logger.error(f"[AUDIO][{correlation}][RESAMPLE_ERROR] {type(exc).__name__}: {exc}")
        raise


def _stream_state(stream) -> str:
    values = []
    for name in ("is_active", "is_stopped"):
        try:
            values.append(f"{name}={getattr(stream, name)()}")
        except Exception as exc:
            values.append(f"{name}=UNAVAILABLE({exc})")
    try:
        values.append(f"write_available={stream.get_write_available()}")
    except Exception:
        pass
    try:
        values.append(f"cpu_load={stream.get_cpu_load()}")
    except Exception:
        pass
    try:
        values.append(f"latency={stream.get_output_latency()}")
    except Exception:
        pass
    return " ".join(values)


def _stream_probe(stream) -> dict:
    values = {}
    for name, attr in (("active", "is_active"), ("stopped", "is_stopped"), ("closed", "closed")):
        try:
            value = getattr(stream, attr)
            values[name] = value() if callable(value) else value
        except Exception as exc:
            values[name] = f"UNKNOWN({exc})"
    try:
        values["write_available"] = stream.get_write_available()
    except Exception as exc:
        values["write_available"] = f"UNKNOWN({exc})"
    return values


def _log_stream_probe(stage: str, correlation: str, stream) -> None:
    values = _stream_probe(stream)
    logger.debug(
        f"[AUDIO][{correlation}][{stage}]\n"
        f"stream_active={values['active']}\nstream_stopped={values['stopped']}\n"
        f"stream_closed={values['closed']}\nwrite_available={values['write_available']}"
    )


class AudioOutput:
    """
    Hardware audio output controller pinned to physical Realtek speaker.
    Responsible for stream initialization, PCM format validation, chunked playback,
    instant stop, and detailed lifecycle logging.
    """

    def __init__(self):
        self._pa: Optional[pyaudio.PyAudio] = None
        self._device_info: Optional[AudioDeviceStatus] = None
        self._lock = threading.RLock()
        self._current_stream = None
        self._is_playing = False
        self._stop_requested = threading.Event()
        self._active_request_id: Optional[str] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._last_playback_result: Dict = {}

    def initialize(self) -> AudioDeviceStatus:
        """Initializes PyAudio and resolves the verified Realtek speaker endpoint."""
        with self._lock:
            if self._pa is None:
                if pyaudio is None:
                    raise RuntimeError("PyAudio is not installed or unavailable.")
                self._pa = pyaudio.PyAudio()

            # Resolve physical Realtek endpoint
            device_index, name, host_api, default_rate, max_ch = self._resolve_realtek_device()
            self._device_info = AudioDeviceStatus(
                device_index=device_index,
                name=name,
                host_api=host_api,
                sample_rate=default_rate,
                channels=max(max_ch, 2),
                is_active=True,
                is_pinned=True,
            )
            logger.info(
                f"[AUDIO_OUTPUT][INIT] Resolved verified device_index={device_index} "
                f"device_name=\"{name}\" host_api=\"{host_api}\" rate={default_rate} channels={self._device_info.channels}"
            )
            return self._device_info

    def _resolve_realtek_device(self) -> Tuple[int, str, str, int, int]:
        """Resolves active output device: explicit SAM_OUTPUT_DEVICE -> Windows default -> Realtek fallback.

        Supports DirectSound, MME, and WASAPI (fixes silent output when Bluetooth headphones
        such as OnePlus Buds 4 are active or when Realtek WASAPI is unavailable).
        """
        dev_count = self._pa.get_device_count()
        candidates = []
        pref_sub = os.getenv("SAM_OUTPUT_DEVICE", "").strip().lower()

        for i in range(dev_count):
            try:
                info = self._pa.get_device_info_by_index(i)
                if info.get("maxOutputChannels", 0) <= 0:
                    continue
                name = info.get("name", "")
                host_api_idx = info.get("hostApi", 0)
                api_name = self._pa.get_host_api_info_by_index(host_api_idx).get("name", "")
                low = name.lower()
                if "primary sound driver" in low or "microsoft sound mapper" in low:
                    continue
                is_virtual = any(k in low for k in ("virtual", "voicemeeter", "cable"))
                is_realtek = "realtek" in low and "speaker" in low
                is_directsound = "directsound" in api_name.lower()
                candidates.append((i, name, api_name, int(info.get("defaultSampleRate", 44100)), int(info.get("maxOutputChannels", 2)), is_realtek, is_directsound, is_virtual))
            except Exception:
                continue

        # 1. Explicit owner override
        if pref_sub:
            for c in candidates:
                if pref_sub in c[1].lower() and c[6]:
                    return c[0], c[1], c[2], c[3], c[4]
            for c in candidates:
                if pref_sub in c[1].lower():
                    return c[0], c[1], c[2], c[3], c[4]

        # 2. Active Windows default output device (e.g., Bluetooth headphones when plugged in!)
        try:
            def_info = self._pa.get_default_output_device_info()
            def_name = str(def_info.get("name") or "").strip().lower() if isinstance(def_info, dict) else ""
            if def_name and not any(k in def_name for k in ("virtual", "voicemeeter", "cable")):
                # Match same physical device preferring DirectSound > MME > WASAPI for sample-rate reliability
                matching = [c for c in candidates if def_name[:18] in c[1].lower() and not c[7]]
                if matching:
                    matching.sort(key=lambda c: (0 if c[6] else (1 if "mme" in c[2].lower() else 2)))
                    m = matching[0]
                    return m[0], m[1], m[2], m[3], m[4]
                def_api = self._pa.get_host_api_info_by_index(def_info.get("hostApi", 0)).get("name", "Default")
                return int(def_info["index"]), str(def_info["name"]), def_api, int(def_info.get("defaultSampleRate", 44100)), int(def_info.get("maxOutputChannels", 2))
        except Exception:
            pass

        # 3. Physical Realtek speaker fallback (DirectSound > WASAPI > MME)
        realtek_cands = [c for c in candidates if c[5]]
        if realtek_cands:
            realtek_cands.sort(key=lambda c: (0 if c[6] else (1 if "wasapi" in c[2].lower() else 2)))
            r = realtek_cands[0]
            return r[0], r[1], r[2], r[3], r[4]

        # 4. Any non-virtual physical output device (NEVER silently route private voice to virtual cables!)
        non_virt = [c for c in candidates if not c[7]]
        if non_virt:
            n = non_virt[0]
            return n[0], n[1], n[2], n[3], n[4]
        raise RuntimeError("[AUDIO_OUTPUT] No usable physical Windows audio output device found (virtual cables excluded).")

    def get_device_status(self) -> AudioDeviceStatus:
        if self._device_info is None:
            return self.initialize()
        return self._device_info

    def is_playing(self) -> bool:
        return self._is_playing

    def play(
        self,
        pcm: np.ndarray,
        sample_rate: int = 24000,
        channels: int = 2,
        request_id: str = "REQ-001",
        audio_test_id: Optional[str] = None,
        blocking: bool = False,
    ) -> bool:
        """
        Plays PCM audio to the pinned Realtek speaker.
        Automatically handles mono-to-stereo conversion and int16 scaling.
        """
        with self._lock:
            if self._is_playing:
                logger.debug(f"[AUDIO_OUTPUT][{request_id}] Stopping existing playback before starting new request.")
                self.stop()

            self._stop_requested.clear()
            self._active_request_id = request_id

        if blocking:
            return self._execute_playback(pcm, sample_rate, channels, request_id, audio_test_id)
        else:
            self._worker_thread = threading.Thread(
                target=self._execute_playback,
                args=(pcm, sample_rate, channels, request_id, audio_test_id),
                name=f"AudioOutputWorker-{request_id}",
                daemon=True,
            )
            self._worker_thread.start()
            return True

    def _execute_playback(
        self,
        pcm: np.ndarray,
        sample_rate: int,
        channels: int,
        request_id: str,
        audio_test_id: Optional[str] = None,
    ) -> bool:
        """Internal playback execution with strict lifecycle logging."""
        if self._device_info is None:
            self.initialize()
        correlation = audio_test_id or request_id
        original_pcm = pcm
        input_sample_rate = sample_rate
        try:
            target_sr = int(getattr(self._device_info, "sample_rate", 44100) or 44100)
            pcm, sample_rate = _resample_to_production_rate(pcm, sample_rate, channels, correlation, target_rate=target_sr)
        except Exception as exc:
            self._last_playback_result = {"request_id": request_id, "status": "FAILED", "error": f"resample:{exc}"}
            return False

        # Prepare audio buffer
        if isinstance(pcm, np.ndarray):
            if pcm.dtype in (np.float32, np.float64):
                peak = float(np.max(np.abs(pcm))) if len(pcm) > 0 else 0.0
                gain = min(0.95 / max(peak, 1e-4), 2.5) if peak > 0 else 1.0
                boosted = np.clip(pcm * gain, -1.0, 1.0)
                int16_pcm = (boosted * 32767.0).astype(np.int16)
            else:
                int16_pcm = pcm.astype(np.int16)

            if int16_pcm.ndim == 1:
                # Convert mono to stereo
                int16_pcm = np.column_stack((int16_pcm, int16_pcm))
            elif int16_pcm.ndim == 2 and int16_pcm.shape[1] == 1:
                # Handle (N, 1) mono arrays from resample_poly cleanly as stereo!
                int16_pcm = np.repeat(int16_pcm, 2, axis=1)
            channels = int16_pcm.shape[1] if int16_pcm.ndim > 1 else 1
            audio_bytes = int16_pcm.tobytes()
            total_frames = len(int16_pcm)
        elif isinstance(pcm, bytes):
            audio_bytes = pcm
            total_frames = len(pcm) // (2 * channels)
        else:
            logger.error(f"[AUDIO_OUTPUT][{request_id}] Unsupported PCM type: {type(pcm)}")
            return False

        duration_sec = total_frames / float(sample_rate) if sample_rate > 0 else 0.0
        if os.environ.get("SAM_DEBUG_AUDIO_DUMP", "").strip() == "1":
            try:
                from interaction.voice.tts import resolve_audio_debug_dir, write_debug_wav
                out_dir = resolve_audio_debug_dir()
                out_dir.mkdir(parents=True, exist_ok=True)
                safe_corr = "".join(c for c in str(correlation) if c.isalnum() or c in ("-", "_")) or "output"
                capture_path = out_dir / f"debug_p020_{safe_corr}_{int(time.time() * 1000)}.wav"
                write_debug_wav(capture_path, input_sample_rate, np.asarray(original_pcm))
                logger.debug(f"[AUDIO][{correlation}][PCM_CAPTURE] path={capture_path}")
            except Exception as exc:
                logger.error(f"[AUDIO][{correlation}][PCM_CAPTURE_ERROR] {type(exc).__name__}: {exc}")
        pcm_values = np.frombuffer(audio_bytes, dtype=np.int16)
        logger.debug(
            f"[AUDIO][{correlation}][OUTPUT]\n"
            f"AUDIO_TEST_ID={correlation}\nDEVICE_NAME={self._device_info.name}\n"
            f"DEVICE_INDEX={self._device_info.device_index}\nDEVICE_HOST_API={self._device_info.host_api}\n"
            f"DEVICE_SAMPLE_RATE={sample_rate}\nDEVICE_CHANNELS={channels}\nDEVICE_FORMAT=int16\n"
            f"SAMPLE_RATE={sample_rate}\nCHANNELS={channels}\nFRAMES={total_frames}\nBYTES={len(audio_bytes)}\n"
            f"DTYPE=int16\nMIN={int(pcm_values.min()) if pcm_values.size else 0}\n"
            f"MAX={int(pcm_values.max()) if pcm_values.size else 0}\n"
            f"RMS={float(np.sqrt(np.mean(np.square(pcm_values.astype(np.float64))))) if pcm_values.size else 0.0}\n"
            f"PEAK={int(np.max(np.abs(pcm_values))) if pcm_values.size else 0}\n"
            f"NONZERO_RATIO={float(np.count_nonzero(pcm_values) / pcm_values.size) if pcm_values.size else 0.0}"
        )

        # Structured production output log
        logger.debug(
            f"[AUDIO][PRODUCTION_OUTPUT]\n"
            f"device_index={self._device_info.device_index}\n"
            f"device_name=\"{self._device_info.name}\"\n"
            f"host_api=\"{self._device_info.host_api}\"\n"
            f"sample_rate={sample_rate}\n"
            f"channels={channels}"
        )
        logger.debug(
            f"[AUDIO_OUTPUT]\n"
            f"request_id={request_id}\n"
            f"device_index={self._device_info.device_index}\n"
            f"device_name=\"{self._device_info.name}\"\n"
            f"host_api=\"{self._device_info.host_api}\"\n"
            f"sample_rate={sample_rate}\n"
            f"channels={channels}\n"
            f"frames={total_frames}\n"
            f"bytes={len(audio_bytes)}\n"
            f"duration={duration_sec:.3f}"
        )

        stream = None
        interrupted = False
        playback_begin = time.monotonic()
        write_started_at = None
        close_finished_at = None

        try:
            logger.debug(
                f"[AUDIO][{correlation}][STREAM_OPEN_BEGIN]\n"
                f"device_name={self._device_info.name}\n"
                f"device_index={self._device_info.device_index}\n"
                f"host_api={self._device_info.host_api}\n"
                f"sample_rate={sample_rate}\nchannels={channels}\n"
                f"dtype=int16\nframes={total_frames}\nbytes={len(audio_bytes)}\n"
                f"duration_seconds={duration_sec:.6f}"
            )
            logger.debug(f"[AUDIO][OPEN] request_id={request_id}")
            logger.debug(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_OPEN]")
            try:
                stream = self._pa.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=sample_rate,
                    output=True,
                    output_device_index=self._device_info.device_index,
                    frames_per_buffer=1024,
                )
            except Exception as err:
                logger.error(f"[AUDIO][{correlation}][STREAM_OPEN_ERROR] {type(err).__name__}: {err}")
                raise
            with self._lock:
                self._current_stream = stream
                self._is_playing = True
            _log_stream_probe("STREAM_OPEN_END", correlation, stream)
            try:
                from core.latency_instrumentation import mark_audio
                mark_audio(audio_test_id, "AUDIO_PLAYBACK_START")
            except Exception:
                pass

            logger.debug(f"[AUDIO][START] request_id={request_id}")
            logger.debug(f"[AUDIO][{correlation}][STREAM_START_BEGIN] explicit_start_not_used")
            logger.debug(f"[AUDIO][{correlation}][STREAM_START_END] explicit_start_not_used {_stream_state(stream)}")
            logger.debug(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_STARTED]")

            chunk_size = 4096
            offset = 0
            write_started_at = time.perf_counter()
            while offset < len(audio_bytes):
                if self._stop_requested.is_set():
                    interrupted = True
                    logger.debug(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_STOP] Playback stopped by request.")
                    break
                chunk = audio_bytes[offset:offset + chunk_size]
                frames_to_write = len(chunk) // (2 * channels)
                logger.debug(
                    f"[AUDIO][{correlation}][WRITE_BEGIN]\nframes_to_write={frames_to_write}\n"
                    f"bytes_to_write={len(chunk)}\nstream_active={_stream_probe(stream)['active']}\n"
                    f"stream_stopped={_stream_probe(stream)['stopped']}\n"
                    f"write_available={_stream_probe(stream)['write_available']}"
                )
                try:
                    write_return = stream.write(chunk)
                except Exception as err:
                    logger.error(f"[AUDIO][{correlation}][WRITE_ERROR] {type(err).__name__}: {err}")
                    raise
                logger.debug(
                    f"[AUDIO][{correlation}][WRITE_END]\nwrite_return={write_return}\n"
                    f"stream_active={_stream_probe(stream)['active']}\n"
                    f"stream_stopped={_stream_probe(stream)['stopped']}\n"
                    f"stream_closed={_stream_probe(stream)['closed']}"
                )
                offset += chunk_size

            logger.debug(f"[AUDIO][{correlation}][OUTPUT] WRITE_END bytes_written={min(offset, len(audio_bytes))} {_stream_state(stream)}")
            logger.debug(f"[AUDIO][WRITE] request_id={request_id} bytes_written={min(offset, len(audio_bytes))}")
            logger.debug(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_WRITE] bytes_written={min(offset, len(audio_bytes))}")

            if not interrupted:
                logger.debug(f"[AUDIO][{correlation}][DRAIN_BEGIN] {_stream_state(stream)}")
                logger.debug(f"[AUDIO][{correlation}][OUTPUT] DRAIN_BEGIN {_stream_state(stream)}")
                logger.debug(f"[AUDIO][DRAIN] request_id={request_id}")
                logger.debug(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_DRAIN]")
                # Calculate remaining playback time to allow hardware/DMA buffer to complete
                drain_deadline = playback_begin + minimum_playback_lifetime_seconds(total_frames, sample_rate)
                # Sleep in small slices to remain responsive to stop requests
                while time.monotonic() < drain_deadline:
                    if self._stop_requested.is_set():
                        interrupted = True
                        break
                    time.sleep(0.02)
                logger.debug(f"[AUDIO][{correlation}][OUTPUT] DRAIN_END {_stream_state(stream)}")
                logger.debug(f"[AUDIO][{correlation}][DRAIN_END] elapsed_seconds={time.monotonic() - playback_begin:.6f}")

        except Exception as err:
            logger.error(f"[AUDIO_OUTPUT][{request_id}] Playback error: {err}", exc_info=True)
            return False
        finally:
            with self._lock:
                self._is_playing = False
                self._current_stream = None

            if stream is not None:
                logger.debug(
                    f"[AUDIO][{correlation}][PRE_CLOSE]\nstream_active={_stream_probe(stream)['active']}\n"
                    f"stream_stopped={_stream_probe(stream)['stopped']}\n"
                    f"stream_closed={_stream_probe(stream)['closed']}\n"
                    f"elapsed_since_write_ms={(time.perf_counter() - write_started_at) * 1000 if write_started_at else 'UNKNOWN'}"
                )
                logger.debug(f"[AUDIO][{correlation}][STOP_BEGIN]")
                try:
                    stream.stop_stream()
                except Exception:
                    pass
                logger.debug(f"[AUDIO][{correlation}][STOP_END] {_stream_state(stream)}")
                logger.debug(f"[AUDIO][{correlation}][CLOSE_BEGIN]")
                try:
                    stream.close()
                except Exception:
                    pass
                close_finished_at = time.perf_counter()
                logger.debug(f"[AUDIO][{correlation}][CLOSE_END]")
                lifetime_ms = (close_finished_at - playback_begin) * 1000
                logger.debug(
                    f"[AUDIO][{correlation}][LIFETIME]\nEXPECTED_AUDIO_DURATION_MS={duration_sec * 1000:.3f}\n"
                    f"ACTUAL_PLAYBACK_LIFETIME_MS={lifetime_ms:.3f}\n"
                    f"AUDIO_LIFETIME_SUFFICIENT={'YES' if lifetime_ms >= duration_sec * 1000 else 'NO'}"
                )
                logger.debug(f"[AUDIO][CLOSE] request_id={request_id}")
                logger.debug(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_CLOSE]")
                logger.debug(f"[AUDIO][{correlation}][OUTPUT] STREAM_STOP STREAM_CLOSE {_stream_state(stream)}")

            elapsed = time.monotonic() - playback_begin
            term_status = "INTERRUPTED" if interrupted else "COMPLETED"
            self._last_playback_result = {
                "request_id": request_id,
                "status": term_status,
                "device_name": self._device_info.name,
                "host_api": self._device_info.host_api,
                "sample_rate": sample_rate,
                "channels": channels,
                "frames": total_frames,
                "expected_sec": round(duration_sec, 3),
                "elapsed_sec": round(elapsed, 3),
            }
            logger.debug(
                f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_COMPLETED] "
                f"interrupted={interrupted} elapsed_sec={elapsed:.3f} expected_sec={duration_sec:.3f}"
            )

        return not interrupted

    def stop(self, request_id: Optional[str] = None) -> None:
        """Interrupts playback immediately."""
        with self._lock:
            self._stop_requested.set()
            req = request_id or self._active_request_id or "UNKNOWN"
            logger.debug(f"[AUDIO_OUTPUT][{req}][STOP_REQUESTED]")

        if self._worker_thread and self._worker_thread.is_alive():
            if threading.current_thread() != self._worker_thread:
                self._worker_thread.join(timeout=0.5)

    def shutdown(self) -> None:
        """Stops active playback and terminates PyAudio instance."""
        logger.info("[AUDIO_OUTPUT] Shutting down audio output...")
        self.stop()
        with self._lock:
            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None
            self._device_info = None
            logger.info("[AUDIO_OUTPUT] Audio output shut down successfully.")
