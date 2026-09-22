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
from voice_runtime.runtime_state import AudioDeviceStatus

try:
    import pyaudio
except ImportError:
    pyaudio = None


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
        """Pins output strictly to physical Realtek speaker (Speaker (Realtek(R) Audio))."""
        dev_count = self._pa.get_device_count()
        candidates = []

        for i in range(dev_count):
            try:
                info = self._pa.get_device_info_by_index(i)
                if info.get("maxOutputChannels", 0) <= 0:
                    continue
                name = info.get("name", "")
                host_api_idx = info.get("hostApi", 0)
                api_name = self._pa.get_host_api_info_by_index(host_api_idx).get("name", "")
                
                # Check for physical Realtek speaker
                is_realtek = "realtek" in name.lower() and "speaker" in name.lower()
                is_directsound = "directsound" in api_name.lower()
                is_primary_sound_driver = "primary sound driver" in name.lower()
                
                if is_primary_sound_driver:
                    # Explicitly skip Primary Sound Driver
                    continue

                candidates.append((i, name, api_name, int(info.get("defaultSampleRate", 24000)), int(info.get("maxOutputChannels", 2)), is_realtek, is_directsound))
            except Exception:
                continue

        # Priority 1: Realtek + DirectSound
        for c in candidates:
            if c[5] and c[6]:
                return c[0], c[1], c[2], c[3], c[4]

        # Priority 2: Realtek (any host API, e.g. WASAPI or MME)
        for c in candidates:
            if c[5]:
                return c[0], c[1], c[2], c[3], c[4]

        # Priority 3: Any physical speaker excluding mapper/primary sound driver
        for c in candidates:
            if "speaker" in c[1].lower():
                return c[0], c[1], c[2], c[3], c[4]

        # Reject if only Primary Sound Driver or nothing is found
        raise RuntimeError(
            "[AUDIO_OUTPUT] Failed to resolve physical 'Speaker (Realtek(R) Audio)' device. "
            "Primary Sound Driver resolution rejected by production policy."
        )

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
        blocking: bool = False,
    ) -> bool:
        """
        Plays PCM audio to the pinned Realtek speaker.
        Automatically handles mono-to-stereo conversion and int16 scaling.
        """
        with self._lock:
            if self._is_playing:
                logger.info(f"[AUDIO_OUTPUT][{request_id}] Stopping existing playback before starting new request.")
                self.stop()

            self._stop_requested.clear()
            self._active_request_id = request_id

        if blocking:
            return self._execute_playback(pcm, sample_rate, channels, request_id)
        else:
            self._worker_thread = threading.Thread(
                target=self._execute_playback,
                args=(pcm, sample_rate, channels, request_id),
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
    ) -> bool:
        """Internal playback execution with strict lifecycle logging."""
        if self._device_info is None:
            self.initialize()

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

        # Structured production output log
        logger.info(
            f"[AUDIO][PRODUCTION_OUTPUT]\n"
            f"device_index={self._device_info.device_index}\n"
            f"device_name=\"{self._device_info.name}\"\n"
            f"host_api=\"{self._device_info.host_api}\"\n"
            f"sample_rate={sample_rate}\n"
            f"channels={channels}"
        )
        logger.info(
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
        t_start = time.time()

        try:
            logger.info(f"[AUDIO][OPEN] request_id={request_id}")
            logger.info(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_OPEN]")
            stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=channels,
                rate=sample_rate,
                output=True,
                output_device_index=self._device_info.device_index,
                frames_per_buffer=1024,
            )
            with self._lock:
                self._current_stream = stream
                self._is_playing = True

            logger.info(f"[AUDIO][START] request_id={request_id}")
            logger.info(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_STARTED]")

            chunk_size = 4096
            offset = 0
            while offset < len(audio_bytes):
                if self._stop_requested.is_set():
                    interrupted = True
                    logger.info(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_STOP] Playback stopped by request.")
                    break
                chunk = audio_bytes[offset:offset + chunk_size]
                stream.write(chunk)
                offset += chunk_size

            logger.info(f"[AUDIO][WRITE] request_id={request_id} bytes_written={min(offset, len(audio_bytes))}")
            logger.info(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_WRITE] bytes_written={min(offset, len(audio_bytes))}")

            if not interrupted:
                logger.info(f"[AUDIO][DRAIN] request_id={request_id}")
                logger.info(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_DRAIN]")
                # Calculate remaining playback time to allow hardware/DMA buffer to complete
                elapsed_so_far = time.time() - t_start
                remaining_sec = max(0.0, duration_sec - elapsed_so_far)
                # Sleep in small slices to remain responsive to stop requests
                drain_deadline = time.time() + remaining_sec + 0.08
                while time.time() < drain_deadline:
                    if self._stop_requested.is_set():
                        interrupted = True
                        break
                    time.sleep(0.02)

        except Exception as err:
            logger.error(f"[AUDIO_OUTPUT][{request_id}] Playback error: {err}", exc_info=True)
            return False
        finally:
            with self._lock:
                self._is_playing = False
                self._current_stream = None

            if stream is not None:
                try:
                    stream.stop_stream()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
                logger.info(f"[AUDIO][CLOSE] request_id={request_id}")
                logger.info(f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_CLOSE]")

            elapsed = time.time() - t_start
            logger.info(
                f"[AUDIO_OUTPUT][{request_id}][AUDIO_OUTPUT_COMPLETED] "
                f"interrupted={interrupted} elapsed_sec={elapsed:.3f} expected_sec={duration_sec:.3f}"
            )

        return not interrupted

    def stop(self, request_id: Optional[str] = None) -> None:
        """Interrupts playback immediately."""
        with self._lock:
            self._stop_requested.set()
            req = request_id or self._active_request_id or "UNKNOWN"
            logger.info(f"[AUDIO_OUTPUT][{req}][STOP_REQUESTED]")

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
