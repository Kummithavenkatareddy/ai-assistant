"""
Isolated Microphone Capture and Audio Processing.

Strictly captures 16,000 Hz, 1-channel (mono), 16-bit PCM streaming audio
for wake-word evaluation. Does not depend on any Sam production runtime
or microphone managers.
"""

import sys
import time
import wave
from pathlib import Path
from typing import Generator, Optional, Tuple, Dict, Any, List

import numpy as np

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    try:
        import pyaudio
    except ImportError:
        pyaudio = None

try:
    from scipy.signal import resample_poly
except ImportError:
    resample_poly = None

from config import (
    SAMPLE_RATE,
    CHANNELS,
    SAMPLE_WIDTH,
    CHUNK_SAMPLES,
    CHUNK_DURATION_MS,
    RECORDINGS_DIR,
)


def get_pyaudio_instance():
    """Create and return a new PyAudio instance."""
    if pyaudio is None:
        raise RuntimeError(
            "PyAudio / PyAudioWPatch is not installed. Please install 'PyAudioWPatch' to capture audio."
        )
    return pyaudio.PyAudio()


def list_audio_devices() -> List[Dict[str, Any]]:
    """Enumerate all available input devices."""
    pa = get_pyaudio_instance()
    devices = []
    default_index = -1
    try:
        default_dev = pa.get_default_input_device_info()
        default_index = default_dev.get("index", -1)
    except Exception:
        pass

    for i in range(pa.get_device_count()):
        try:
            info = pa.get_device_info_by_index(i)
            if info.get("maxInputChannels", 0) > 0:
                host_api = pa.get_host_api_info_by_index(info.get("hostApi", 0)).get("name", "Unknown")
                devices.append({
                    "index": i,
                    "name": info.get("name", "Unknown"),
                    "max_input_channels": info.get("maxInputChannels", 0),
                    "default_sample_rate": int(info.get("defaultSampleRate", 0)),
                    "host_api": host_api,
                    "is_default": (i == default_index),
                })
        except Exception:
            continue

    pa.terminate()
    return devices


def print_audio_devices(devices: Optional[List[Dict[str, Any]]] = None) -> None:
    """Print all input devices in a clear table."""
    if devices is None:
        devices = list_audio_devices()

    print("\n" + "=" * 65)
    print("AVAILABLE AUDIO INPUT DEVICES")
    print("=" * 65)
    if not devices:
        print("  [!] No input devices detected.")
        print("=" * 65 + "\n")
        return

    for dev in devices:
        def_flag = " [SYSTEM DEFAULT]" if dev["is_default"] else ""
        print(
            f"  Index {dev['index']:>2}: {dev['name']}{def_flag}\n"
            f"            Host API: {dev['host_api']} | Channels: {dev['max_input_channels']} | Native Rate: {dev['default_sample_rate']} Hz"
        )
    print("=" * 65 + "\n")


def select_input_device(device_index: Optional[int] = None) -> Dict[str, Any]:
    """
    Select an audio input device.
    If device_index is None, automatically selects the system default or best microphone.
    """
    devices = list_audio_devices()
    if not devices:
        raise RuntimeError("No audio input devices found on this system.")

    if device_index is not None:
        matched = [d for d in devices if d["index"] == device_index]
        if not matched:
            valid_indices = [d["index"] for d in devices]
            raise ValueError(
                f"Invalid device index: {device_index}. Valid input device indices: {valid_indices}"
            )
        return matched[0]

    # Look for default input device first
    for dev in devices:
        if dev["is_default"]:
            return dev

    # Otherwise return the first available input device
    return devices[0]


class MicrophoneStream:
    """
    Continuous audio capture stream.
    Produces 16,000 Hz, 1-channel, 16-bit PCM chunks of size CHUNK_SAMPLES (1280).
    """

    def __init__(self, device_index: Optional[int] = None, target_chunk_size: int = CHUNK_SAMPLES):
        self.target_chunk_size = target_chunk_size
        self.device_info = select_input_device(device_index)
        self.device_index = self.device_info["index"]
        self.pa = get_pyaudio_instance()
        self.stream = None
        self._is_running = False

        # Native hardware parameters
        self.native_rate = self.device_info["default_sample_rate"]
        self.native_channels = self.device_info["max_input_channels"]
        self.use_direct_16k = False

        # Internal buffer for resampled 16kHz mono audio
        self._pcm_buffer = bytearray()

    def _setup_stream(self):
        """Attempts direct 16kHz mono open, falls back to native rate & channels."""
        # 1. Try direct 16kHz mono
        try:
            self.stream = self.pa.open(
                format=pyaudio.paInt16,
                channels=CHANNELS,
                rate=SAMPLE_RATE,
                input=True,
                input_device_index=self.device_index,
                frames_per_buffer=self.target_chunk_size,
            )
            self.use_direct_16k = True
            self.capture_rate = SAMPLE_RATE
            self.capture_channels = CHANNELS
            return
        except Exception:
            # Fall back to native rate and channels
            self.use_direct_16k = False

        # 2. Native open with downmix & resample
        self.capture_rate = self.native_rate
        self.capture_channels = self.native_channels
        self.native_chunk_frames = max(int(self.capture_rate * (CHUNK_DURATION_MS / 1000.0)), 512)

        self.stream = self.pa.open(
            format=pyaudio.paInt16,
            channels=self.capture_channels,
            rate=self.capture_rate,
            input=True,
            input_device_index=self.device_index,
            frames_per_buffer=self.native_chunk_frames,
        )

    def start(self):
        """Open and start audio stream."""
        if self._is_running:
            return
        self._setup_stream()
        self._is_running = True
        self._print_active_device()

    def _print_active_device(self):
        """Print clear startup metadata about active capture device."""
        print("=" * 60)
        print("ACTIVE INPUT DEVICE:")
        print(f"NAME:        {self.device_info['name']}")
        print(f"INDEX:       {self.device_index}")
        print(f"HOST API:    {self.device_info['host_api']}")
        print(f"SAMPLE RATE: {SAMPLE_RATE} Hz (Capture: {self.capture_rate} Hz)")
        print(f"CHANNELS:    {CHANNELS} (mono) (Capture: {self.capture_channels})")
        print("=" * 60)

    def read_chunk(self) -> Optional[np.ndarray]:
        """
        Read exactly one chunk of 16kHz mono int16 samples (size = target_chunk_size).
        Returns None if stream is closed.
        """
        if not self._is_running or self.stream is None:
            return None

        bytes_needed = self.target_chunk_size * SAMPLE_WIDTH

        if self.use_direct_16k:
            try:
                raw_bytes = self.stream.read(self.target_chunk_size, exception_on_overflow=False)
                return np.frombuffer(raw_bytes, dtype=np.int16)
            except Exception as e:
                if not self._is_running:
                    return None
                raise e

        # Using native rate + downsample
        while len(self._pcm_buffer) < bytes_needed:
            try:
                raw_bytes = self.stream.read(self.native_chunk_frames, exception_on_overflow=False)
            except Exception as e:
                if not self._is_running:
                    return None
                raise e

            # Convert raw bytes to numpy array
            audio = np.frombuffer(raw_bytes, dtype=np.int16)

            # Downmix multi-channel to mono
            if self.capture_channels > 1 and len(audio) % self.capture_channels == 0:
                audio = audio.reshape(-1, self.capture_channels).mean(axis=1).astype(np.int16)

            # Resample to 16,000 Hz if needed
            if self.capture_rate != SAMPLE_RATE:
                audio = self._resample_int16(audio, self.capture_rate, SAMPLE_RATE)

            self._pcm_buffer.extend(audio.tobytes())

        chunk_bytes = bytes(self._pcm_buffer[:bytes_needed])
        del self._pcm_buffer[:bytes_needed]
        return np.frombuffer(chunk_bytes, dtype=np.int16)

    def _resample_int16(self, audio: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
        """High-quality or linear resample of int16 audio."""
        if orig_sr == target_sr:
            return audio

        if resample_poly is not None:
            # Polyphase resampling using gcd
            from math import gcd
            g = gcd(orig_sr, target_sr)
            up = target_sr // g
            down = orig_sr // g
            resampled = resample_poly(audio.astype(np.float32), up, down)
            return np.clip(resampled, -32768, 32767).astype(np.int16)

        # Fallback to linear interpolation
        duration = len(audio) / orig_sr
        target_len = int(duration * target_sr)
        old_indices = np.linspace(0, len(audio) - 1, len(audio))
        new_indices = np.linspace(0, len(audio) - 1, target_len)
        resampled = np.interp(new_indices, old_indices, audio)
        return np.clip(resampled, -32768, 32767).astype(np.int16)

    def stream_chunks(self) -> Generator[np.ndarray, None, None]:
        """Generator yielding int16 numpy arrays continuously."""
        self.start()
        try:
            while self._is_running:
                chunk = self.read_chunk()
                if chunk is not None:
                    yield chunk
        finally:
            self.close()

    def close(self):
        """Gracefully stop and close audio stream and PortAudio."""
        self._is_running = False
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        if self.pa is not None:
            try:
                self.pa.terminate()
            except Exception:
                pass
            self.pa = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


def record_clip(
    output_path: Path,
    duration_seconds: float = 3.0,
    device_index: Optional[int] = None,
) -> Path:
    """
    Record an audio clip strictly formatted as 16,000 Hz, mono, 16-bit PCM WAV.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"\nRecording {duration_seconds:.1f}s to: {output_path.name} ...")
    stream = MicrophoneStream(device_index=device_index)
    stream.start()

    num_chunks = int(duration_seconds * SAMPLE_RATE / CHUNK_SAMPLES)
    frames: List[bytes] = []

    try:
        for _ in range(num_chunks):
            chunk = stream.read_chunk()
            if chunk is not None:
                frames.append(chunk.tobytes())
    finally:
        stream.close()

    # Write WAV file
    with wave.open(str(output_path), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(b"".join(frames))

    print(f"Saved: {output_path} ({output_path.stat().st_size} bytes)")
    return output_path
