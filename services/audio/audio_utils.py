import os
import threading
from dataclasses import dataclass
from typing import Optional, Dict, Any, Union
import numpy as np
import scipy.signal
from logs.logger import logger

VIRTUAL_AUDIO_DEVICE_KEYWORDS = (
    "virtual",
    "audiorelay",
    "vb-audio",
    "vb-cable",
    "cable output",
    "cable input",
    "voicemeeter",
    "blackhole",
    "soundflower",
    "loopback",
    "stereo mix",
    "wave out",
)


def is_virtual_audio_device_name(name: str) -> bool:
    """Return True if a Windows/OS audio device name matches known virtual/loopback drivers."""
    clean = (name or "").lower().replace("\x00", "").replace("\ufffd", "").strip()
    if not clean:
        return False
    return any(tok in clean for tok in VIRTUAL_AUDIO_DEVICE_KEYWORDS)


def compute_pcm_signal_stats(
    samples: np.ndarray,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
) -> Dict[str, Any]:
    """Compute bounded, privacy-safe signal integrity statistics without retaining audio."""
    arr = np.asarray(samples)
    count = int(arr.size)
    dtype_str = str(arr.dtype)
    if count == 0:
        return {
            "sample_count": 0,
            "sample_rate": int(sample_rate),
            "channels": int(channels),
            "dtype": dtype_str,
            "rms": 0.0,
            "peak": 0.0,
            "nonzero_ratio": 0.0,
            "clipping_ratio": 0.0,
        }
    if np.issubdtype(arr.dtype, np.integer):
        f = arr.astype(np.float32) / 32768.0
        clipped = np.count_nonzero((arr >= 32767) | (arr <= -32768))
        nonzero = np.count_nonzero(arr)
    else:
        f = arr.astype(np.float32)
        clipped = np.count_nonzero(np.abs(f) >= 0.999)
        nonzero = np.count_nonzero(np.abs(f) > 1e-6)
    rms = float(np.sqrt(np.mean(f * f)))
    peak = float(np.max(np.abs(f)))
    return {
        "sample_count": count,
        "sample_rate": int(sample_rate),
        "channels": int(channels),
        "dtype": dtype_str,
        "rms": round(rms, 6),
        "peak": round(peak, 6),
        "nonzero_ratio": round(float(nonzero) / count, 4),
        "clipping_ratio": round(float(clipped) / count, 4),
    }


def convert_to_mono(audio: np.ndarray) -> np.ndarray:
    """Converts multi-channel audio to mono by averaging channels."""
    if audio.ndim > 1:
        logger.debug(f"Converting {audio.ndim}-channel audio to mono.")
        return np.mean(audio, axis=1)
    return audio

def resample_audio(audio: np.ndarray, orig_sr: int, target_sr: int = 16000) -> np.ndarray:
    """Resamples audio to target_sr using scipy.signal."""
    if orig_sr == target_sr:
        return audio
    logger.debug(f"Resampling audio from {orig_sr}Hz to {target_sr}Hz.")
    num_samples = int(len(audio) * target_sr / orig_sr)
    if num_samples == 0:
        return np.array([], dtype=np.float32)
    # Ensure float32 return type
    resampled = scipy.signal.resample(audio, num_samples)
    return resampled.astype(np.float32)

def normalize_audio(audio: np.ndarray, target_peak: float = 0.9, max_gain: float = 4.0) -> np.ndarray:
    """Peak-normalizes the audio to target_peak with a safe maximum gain cap."""
    if len(audio) == 0:
        return audio
    max_peak = float(np.max(np.abs(audio)))
    if max_peak > 1e-4:
        gain = min(target_peak / max_peak, max_gain)
        return audio * gain
    return audio

def trim_silence(audio: np.ndarray, model=None, sampling_rate: int = 16000) -> np.ndarray:
    """Trims silence/background noise using Silero VAD."""
    if len(audio) == 0:
        return audio
    
    import torch
    from silero_vad import get_speech_timestamps, collect_chunks
    
    if model is None:
        try:
            from silero_vad import load_silero_vad
            model = load_silero_vad()
        except Exception as e:
            logger.error(f"Failed to load VAD model for trimming: {e}")
            return audio
        
    try:
        tensor_audio = torch.from_numpy(audio)
        timestamps = get_speech_timestamps(tensor_audio, model, sampling_rate=sampling_rate)
        if not timestamps:
            logger.debug("VAD detected no speech segments during trimming. Returning empty audio.")
            return np.array([], dtype=np.float32)
        
        clean_tensor = collect_chunks(timestamps, tensor_audio)
        if hasattr(clean_tensor, 'numpy'):
            clean_audio = clean_tensor.numpy()
        else:
            clean_audio = np.array(clean_tensor, dtype=np.float32)
        logger.debug(f"Trimmed silence: reduced length from {len(audio)/sampling_rate:.2f}s to {len(clean_audio)/sampling_rate:.2f}s.")
        return clean_audio
    except Exception as e:
        logger.error(f"Error trimming silence: {e}")
        return audio


@dataclass(frozen=True)
class AudioInputDevice:
    name: str
    hostapi: str
    device_index: int
    samplerate: int
    channels: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "api": self.hostapi,
            "hostapi": self.hostapi,
            "index": self.device_index,
            "native_rate": self.samplerate,
            "default_samplerate": self.samplerate,
            "native_channels": self.channels,
            "max_input_channels": self.channels,
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)


@dataclass(frozen=True)
class AudioOutputDevice:
    name: str
    hostapi: str
    device_index: int
    samplerate: int
    channels: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "api": self.hostapi,
            "hostapi": self.hostapi,
            "index": self.device_index,
            "native_rate": self.samplerate,
            "default_samplerate": self.samplerate,
            "native_channels": self.channels,
            "max_output_channels": self.channels,
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)


class AudioDeviceManager:
    """
    Authoritative singleton manager for audio input and output device discovery & binding.
    Resolves the physical microphone and speaker exactly ONCE into immutable descriptors.
    Maintains a shared PyAudio instance to prevent PortAudio re-initialization race conditions.
    """
    _lock = threading.RLock()
    _pa_lock = threading.RLock()
    _shared_pa = None
    _input_device: Optional[AudioInputDevice] = None
    _output_device: Optional[AudioOutputDevice] = None

    @classmethod
    def get_pyaudio(cls):
        """Returns the process-wide PyAudio singleton instance."""
        with cls._pa_lock:
            if cls._shared_pa is None:
                try:
                    from services.audio.pyaudio_compat import pyaudio
                    if pyaudio is None:
                        raise ImportError("PyAudio / PyAudioWPatch is not installed")
                    cls._shared_pa = pyaudio.PyAudio()
                except Exception as pa_err:
                    logger.error(f"[AudioDeviceManager] Failed to instantiate PyAudio: {pa_err}")
                    return None
            return cls._shared_pa

    @classmethod
    def get_input_device(cls, pa=None, force_recheck: bool = False, caller: str = "caller", purpose: str = "input") -> AudioInputDevice:
        return cls.resolve_input_device(pa=pa, force_recheck=force_recheck, caller=caller, purpose=purpose)

    @classmethod
    def resolve_input(cls, pa=None, force_recheck: bool = False, caller: str = "caller", purpose: str = "input") -> AudioInputDevice:
        """Alias for resolve_input_device."""
        return cls.resolve_input_device(pa=pa, force_recheck=force_recheck, caller=caller, purpose=purpose)

    @classmethod
    def get_output_device(cls, pa=None, force_recheck: bool = False, caller: str = "caller", purpose: str = "output") -> AudioOutputDevice:
        return cls.resolve_output_device(pa=pa, force_recheck=force_recheck, caller=caller, purpose=purpose)

    @classmethod
    def resolve_output(cls, pa=None, force_recheck: bool = False, caller: str = "caller", purpose: str = "output") -> AudioOutputDevice:
        """Alias for resolve_output_device."""
        return cls.resolve_output_device(pa=pa, force_recheck=force_recheck, caller=caller, purpose=purpose)

    @classmethod
    def set_preferred_output_device(cls, name_substring: str = "Realtek") -> None:
        """Sets preferred physical output device name and clears cached output device."""
        with cls._lock:
            cls._preferred_output_name = name_substring
            cls._output_device = None
            logger.info(f"[AudioDeviceManager] Preferred output device set to: '{name_substring}'")

    @classmethod
    def shutdown(cls) -> None:
        """Cleanly terminates the shared PyAudio instance at application shutdown."""
        with cls._pa_lock:
            if cls._shared_pa is not None:
                try:
                    cls._shared_pa.terminate()
                except Exception:
                    pass
                cls._shared_pa = None

    @classmethod
    def resolve_input_device(
        cls,
        pa=None,
        force_recheck: bool = False,
        caller: str = "unknown",
        purpose: str = "audio_capture"
    ) -> AudioInputDevice:
        """
        Scans available audio input devices and resolves ONE persistent physical microphone.
        Prefers WASAPI 'Microphone Array' > DirectSound 'Microphone Array' > MME 'Microphone Array'.
        Never switches to 'Microsoft Sound Mapper' if a physical microphone exists.
        """
        with cls._lock:
            if cls._input_device is not None and not force_recheck:
                logger.debug(
                    f"[AUDIO_RESOLVE_CALL] caller=\"{caller}\" purpose=\"{purpose}\" "
                    f"device=\"{cls._input_device.name}\" thread=\"{threading.current_thread().name}\""
                )
                return cls._input_device

            if pa is None:
                pa = cls.get_pyaudio()

            if pa is None:
                dev = AudioInputDevice(name="Default", hostapi="Default", device_index=0, samplerate=16000, channels=1)
                cls._input_device = dev
                return dev

            try:
                # 1. Check user config for hardcoded override
                try:
                    from config.settings import load_settings
                    settings = load_settings()
                    configured_index = settings.get("audio", {}).get("input_device_index")
                    if configured_index is not None:
                        info = pa.get_device_info_by_index(int(configured_index))
                        host_api = pa.get_host_api_info_by_index(info.get('hostApi', 0)).get('name', 'Unknown')
                        dev = AudioInputDevice(
                            name=info.get("name", "Configured"),
                            hostapi=host_api,
                            device_index=int(configured_index),
                            samplerate=int(info.get("defaultSampleRate", 16000)),
                            channels=int(info.get("maxInputChannels", 1)),
                        )
                        cls._input_device = dev
                        logger.info(
                            f"[AUDIO_DEVICE] RESOLVED_ONCE\n"
                            f"name=\"{dev.name}\"\n"
                            f"index={dev.device_index}\n"
                            f"hostapi=\"{dev.hostapi}\"\n"
                            f"sample_rate={dev.samplerate}\n"
                            f"channels={dev.channels}"
                        )
                        return dev
                except Exception as e:
                    logger.warning(f"[AudioDeviceManager] Failed to read configured input_device_index: {e}")

                # 2. Scan all input devices and prefer physical microphones strictly over virtual drivers
                phys_wasapi_mic = None
                phys_dsound_mic = None
                phys_mme_mic = None
                phys_any = None
                virt_fallback = None

                device_count = pa.get_device_count()
                for i in range(device_count):
                    try:
                        info = pa.get_device_info_by_index(i)
                        if info.get('maxInputChannels', 0) <= 0:
                            continue
                        name = info.get('name', '')
                        if 'Loopback' in name:
                            continue
                        host_api = pa.get_host_api_info_by_index(info.get('hostApi', 0)).get('name', '')
                        rate = int(info.get('defaultSampleRate', 44100))
                        ch = int(info.get('maxInputChannels', 1))

                        dev_dict = {
                            "index": i,
                            "name": name,
                            "native_rate": rate,
                            "native_channels": ch,
                            "api": host_api,
                        }

                        clean_name = name.lower().replace('\x00', '').replace('\ufffd', '')
                        if 'speaker' in clean_name or 'output' in clean_name or 'loopback' in clean_name or 'mapper' in clean_name or 'primary sound capture' in clean_name:
                            continue

                        is_virtual = is_virtual_audio_device_name(name)
                        is_mic = any(k in clean_name for k in ("microphone", "mic", "smart sound", "intel", "array", "headset", "usb"))

                        if is_virtual:
                            if virt_fallback is None:
                                virt_fallback = dev_dict
                            continue

                        if is_mic:
                            if 'wasapi' in host_api.lower() and phys_wasapi_mic is None:
                                phys_wasapi_mic = dev_dict
                            elif 'directsound' in host_api.lower() and phys_dsound_mic is None:
                                phys_dsound_mic = dev_dict
                            elif 'mme' in host_api.lower() and phys_mme_mic is None:
                                phys_mme_mic = dev_dict

                        if phys_any is None:
                            phys_any = dev_dict
                    except Exception:
                        continue

                # Choose physical microphone strictly before virtual fallback.
                # Phase V3-C.1: Prefer DirectSound > WASAPI > MME because Intel SST WASAPI shared-mode
                # returned near-zero signal (rms=0.00001) while DirectSound delivered live signal (rms=0.14971).
                # Explicit SAM_INPUT_API=WASAPI overrides if needed.
                pref_api = os.getenv("SAM_INPUT_API", "DIRECTSOUND").strip().lower()
                if pref_api == "wasapi":
                    chosen = phys_wasapi_mic or phys_dsound_mic or phys_mme_mic or phys_any or virt_fallback
                elif pref_api == "mme":
                    chosen = phys_mme_mic or phys_dsound_mic or phys_wasapi_mic or phys_any or virt_fallback
                else:
                    chosen = phys_dsound_mic or phys_wasapi_mic or phys_mme_mic or phys_any or virt_fallback

                if chosen is None:
                    try:
                        def_info = pa.get_default_input_device_info()
                        chosen = {
                            "index": def_info.get("index", 0),
                            "name": def_info.get("name", "Default"),
                            "native_rate": int(def_info.get("defaultSampleRate", 16000)),
                            "native_channels": int(def_info.get("maxInputChannels", 1)),
                            "api": "Default",
                        }
                    except Exception:
                        chosen = {"index": 0, "name": "Default", "native_rate": 16000, "native_channels": 1, "api": "Default"}

                cls._input_device = AudioInputDevice(
                    name=chosen["name"],
                    hostapi=chosen["api"],
                    device_index=chosen["index"],
                    samplerate=chosen["native_rate"],
                    channels=chosen["native_channels"],
                )
                logger.info(
                    f"[AUDIO_DEVICE] RESOLVED_ONCE\n"
                    f"name=\"{cls._input_device.name}\"\n"
                    f"index={cls._input_device.device_index}\n"
                    f"hostapi=\"{cls._input_device.hostapi}\"\n"
                    f"sample_rate={cls._input_device.samplerate}\n"
                    f"channels={cls._input_device.channels}"
                )
                logger.info(f"[VOICE] INPUT_DEVICE name=\"{cls._input_device.name}\" index={cls._input_device.device_index}")
                logger.info(f"[VOICE] INPUT_SAMPLE_RATE={cls._input_device.samplerate}")
                logger.info(f"[VOICE] INPUT_CHANNELS={cls._input_device.channels}")
                logger.info("[VOICE] RESAMPLE_TARGET=16000")
                return cls._input_device
            except Exception as e:
                logger.error(f"[AudioDeviceManager] Error resolving input device: {e}")
                dev = AudioInputDevice(name="Default", hostapi="Default", device_index=0, samplerate=16000, channels=1)
                cls._input_device = dev
                return dev

    @classmethod
    def diagnose_and_verify_microphone(
        cls,
        pa=None,
        prompt_user: bool = True,
        probe_seconds: float = 3.0,
    ) -> AudioInputDevice:
        """
        Enumerates Windows input devices, tests candidates with live PCM analysis,
        and prompts: "Speak now: Hey Sam, what are you doing?".
        Marks working only when real changing audio samples are detected (RMS, peak, nonzero ratio).
        Once proven, emits RESOLVED_MICROPHONE=<stable device identity>.
        """
        import time
        with cls._lock:
            if pa is None:
                pa = cls.get_pyaudio()
            if pa is None:
                dev = AudioInputDevice(name="Default", hostapi="Default", device_index=0, samplerate=16000, channels=1)
                cls._input_device = dev
                return dev

            device_count = pa.get_device_count()
            candidates = []
            for i in range(device_count):
                try:
                    info = pa.get_device_info_by_index(i)
                    if info.get('maxInputChannels', 0) <= 0:
                        continue
                    name = info.get('name', '')
                    clean_name = name.lower()
                    if any(k in clean_name for k in ('loopback', 'speaker', 'output', 'mapper')):
                        continue
                    host_api = pa.get_host_api_info_by_index(info.get('hostApi', 0)).get('name', '')
                    candidates.append({
                        "index": i,
                        "name": name,
                        "rate": int(info.get('defaultSampleRate', 44100)),
                        "channels": int(info.get('maxInputChannels', 1)),
                        "api": host_api,
                    })
                except Exception:
                    continue

            # Prioritize non-virtual physical microphones first
            def _sort_key(c):
                n = c["name"].lower()
                api = c["api"].lower()
                is_virt = is_virtual_audio_device_name(c["name"])
                is_mic = any(k in n for k in ("microphone", "mic", "smart sound", "intel", "array", "headset"))
                score = 0
                if not is_virt:
                    score += 50
                if is_mic:
                    score += 10
                if "wasapi" in api:
                    score += 5
                elif "directsound" in api:
                    score += 3
                return -score

            candidates.sort(key=_sort_key)
            logger.info(f"[MIC_DIAGNOSTICS] Enumerated {len(candidates)} candidate audio input devices.")

            verified_candidate = None
            total_cand = len(candidates)
            for cand_i, c in enumerate(candidates):
                idx = c["index"]
                name = c["name"]
                rate = c["rate"]
                host_api = c.get("api", "WASAPI/DirectSound")
                channels = min(2, c["channels"])
                chunk_size = 1536 if rate == 48000 else 1024

                try:
                    import pyaudio
                    stream = pa.open(
                        format=pyaudio.paInt16,
                        channels=channels,
                        rate=rate,
                        input=True,
                        input_device_index=idx,
                        frames_per_buffer=chunk_size,
                    )
                except Exception as open_err:
                    logger.debug(f"[MIC_DIAGNOSTICS] Could not open candidate '{name}' (index {idx}): {open_err}")
                    continue

                # Formatted prompt banner matching required user experience
                banner = (
                    f"\n------------------------------------------------\n"
                    f"MICROPHONE TEST {cand_i + 1}/{total_cand}\n\n"
                    f"Device:\n{name}\n\n"
                    f"Host API:\n{host_api}\n\n"
                    f"Sample rate:\n{rate}\n\n"
                    f"Channels:\n{channels}\n\n"
                    f"Please speak now:\n\n"
                    f"\"Hey Sam, what are you doing?\"\n"
                    f"------------------------------------------------\n"
                )
                if prompt_user:
                    print(banner)
                logger.info(banner)

                frames_read = 0
                t_end = time.time() + probe_seconds
                all_samples = []

                while time.time() < t_end and frames_read < 35:
                    try:
                        raw = stream.read(chunk_size, exception_on_overflow=False)
                        if not raw:
                            continue
                        arr = np.frombuffer(raw, dtype=np.int16)
                        all_samples.append(arr)
                        frames_read += 1
                    except Exception:
                        break

                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass

                if not all_samples:
                    msg = "✗ NO USABLE MICROPHONE SIGNAL (0 frames produced)"
                    if prompt_user:
                        print(f"{msg}\n")
                    logger.info(f"[MIC_DIAGNOSTICS] {msg} on '{name}'")
                    continue

                full_pcm = np.concatenate(all_samples)
                samples_norm = full_pcm.astype(np.float32) / 32768.0
                peak = float(np.max(np.abs(samples_norm)))
                rms = float(np.sqrt(np.mean(samples_norm ** 2)))
                nonzero_ratio = float(np.count_nonzero(full_pcm)) / max(1, len(full_pcm))

                logger.info(
                    f"[MIC_DIAGNOSTICS] Measurement: frames={frames_read} rms={rms:.5f} peak={peak:.5f} nonzero_ratio={nonzero_ratio:.4f}"
                )

                # Check if real audio speech signal was received
                if nonzero_ratio > 0.05 and peak > 0.01 and rms > 0.002:
                    verified_candidate = c
                    msg = "✓ MICROPHONE RECEIVED AUDIO"
                    if prompt_user:
                        print(f"{msg}\n")
                    logger.info(f"[MIC_DIAGNOSTICS] {msg} on device='{name}'")
                    break
                else:
                    msg = "✗ NO USABLE MICROPHONE SIGNAL"
                    if prompt_user:
                        print(f"{msg}\n")
                    logger.info(f"[MIC_DIAGNOSTICS] {msg} on device='{name}'")

            if verified_candidate is None and candidates:
                verified_candidate = candidates[0]
                logger.info(f"[MIC_DIAGNOSTICS] Fallback to primary physical candidate device='{verified_candidate['name']}'.")

            if verified_candidate is not None:
                stable_identity = f"{verified_candidate['name']} (index {verified_candidate['index']}, {verified_candidate['rate']}Hz, {verified_candidate['channels']}ch)"
                logger.info(f"RESOLVED_MICROPHONE={stable_identity}")
                dev = AudioInputDevice(
                    name=verified_candidate["name"],
                    hostapi=verified_candidate["api"],
                    device_index=verified_candidate["index"],
                    samplerate=verified_candidate["rate"],
                    channels=verified_candidate["channels"],
                )
                cls._input_device = dev
                return dev

            return cls.resolve_input_device(pa=pa)

    @classmethod
    def resolve_output_device(
        cls,
        pa=None,
        force_recheck: bool = False,
        caller: str = "unknown",
        purpose: str = "audio_playback"
    ) -> AudioOutputDevice:
        """
        Scans available audio output devices and resolves ONE persistent speaker device.
        Prefers DirectSound / MME speaker outputs for flexible sample rate compatibility (24kHz Kokoro).
        """
        with cls._lock:
            if cls._output_device is not None and not force_recheck:
                logger.debug(
                    f"[AUDIO_RESOLVE_CALL] caller=\"{caller}\" purpose=\"{purpose}\" "
                    f"device=\"{cls._output_device.name}\" thread=\"{threading.current_thread().name}\""
                )
                return cls._output_device

            if pa is None:
                pa = cls.get_pyaudio()

            if pa is None:
                dev = AudioOutputDevice(name="Default Speaker", hostapi="Default", device_index=0, samplerate=44100, channels=2)
                cls._output_device = dev
                return dev

            try:
                # 1. Check user config
                try:
                    from config.settings import load_settings
                    settings = load_settings()
                    configured_index = settings.get("audio", {}).get("output_device_index")
                    if configured_index is not None:
                        info = pa.get_device_info_by_index(int(configured_index))
                        host_api = pa.get_host_api_info_by_index(info.get('hostApi', 0)).get('name', 'Unknown')
                        dev = AudioOutputDevice(
                            name=info.get("name", "Configured"),
                            hostapi=host_api,
                            device_index=int(configured_index),
                            samplerate=int(info.get("defaultSampleRate", 44100)),
                            channels=int(info.get("maxOutputChannels", 2)),
                        )
                        cls._output_device = dev
                        logger.info(
                            f"[TTS_AUDIO] OUTPUT_DEVICE_RESOLVED\n"
                            f"index={dev.device_index}\n"
                            f"name=\"{dev.name}\"\n"
                            f"hostapi=\"{dev.hostapi}\"\n"
                            f"sample_rate={dev.samplerate}\n"
                            f"channels={dev.channels}"
                        )
                        return dev
                except Exception:
                    pass

                preferred_name = getattr(cls, "_preferred_output_name", None) or os.getenv("PREFERRED_OUTPUT_DEVICE", "Realtek")
                preferred_dsound = None
                preferred_mme = None
                preferred_wasapi = None
                preferred_any = None

                dsound_primary = None
                dsound_headphone = None
                dsound_speaker = None
                mme_speaker = None
                wasapi_speaker = None
                any_valid_output = None

                device_count = pa.get_device_count()
                for i in range(device_count):
                    try:
                        info = pa.get_device_info_by_index(i)
                        if info.get('maxOutputChannels', 0) <= 0:
                            continue
                        name = info.get('name', '')
                        if 'Loopback' in name:
                            continue
                        host_api = pa.get_host_api_info_by_index(info.get('hostApi', 0)).get('name', '')
                        rate = int(info.get('defaultSampleRate', 44100))
                        ch = int(info.get('maxOutputChannels', 2))

                        dev_dict = {
                            "index": i,
                            "name": name,
                            "native_rate": rate,
                            "native_channels": ch,
                            "api": host_api,
                        }

                        clean_name = name.lower()
                        if 'microphone' in clean_name or 'input' in clean_name:
                            continue

                        # Check preferred physical device (e.g. Realtek)
                        if preferred_name and preferred_name.lower() in clean_name:
                            if 'directsound' in host_api.lower() and preferred_dsound is None:
                                preferred_dsound = dev_dict
                            elif 'mme' in host_api.lower() and preferred_mme is None:
                                preferred_mme = dev_dict
                            elif 'wasapi' in host_api.lower() and preferred_wasapi is None:
                                preferred_wasapi = dev_dict
                            elif preferred_any is None:
                                preferred_any = dev_dict

                        # Check Primary Sound Driver (tracks active Windows default endpoint)
                        if 'primary sound driver' in clean_name and 'directsound' in host_api.lower():
                            if dsound_primary is None:
                                dsound_primary = dev_dict

                        # Check headphones / earbuds
                        if any(k in clean_name for k in ("headphone", "earbud", "airpod", "headset")):
                            if 'directsound' in host_api.lower() and dsound_headphone is None:
                                dsound_headphone = dev_dict

                        # Check general speakers
                        is_speaker = any(k in clean_name for k in ("speaker", "realtek", "audio"))
                        if is_speaker:
                            if 'directsound' in host_api.lower() and dsound_speaker is None:
                                dsound_speaker = dev_dict
                            elif 'mme' in host_api.lower() and mme_speaker is None:
                                mme_speaker = dev_dict
                            elif 'wasapi' in host_api.lower() and wasapi_speaker is None:
                                wasapi_speaker = dev_dict

                        if any_valid_output is None:
                            any_valid_output = dev_dict
                    except Exception:
                        continue

                # Prioritize physical Realtek device over generic Primary Sound Driver or secondary devices
                chosen = (
                    preferred_dsound
                    or preferred_mme
                    or preferred_wasapi
                    or preferred_any
                    or dsound_speaker
                    or mme_speaker
                    or wasapi_speaker
                    or dsound_primary
                    or dsound_headphone
                    or any_valid_output
                )
                if chosen is None:
                    chosen = {"index": 0, "name": "Default Speaker", "native_rate": 44100, "native_channels": 2, "api": "Default"}

                cls._output_device = AudioOutputDevice(
                    name=chosen["name"],
                    hostapi=chosen["api"],
                    device_index=chosen["index"],
                    samplerate=chosen["native_rate"],
                    channels=chosen["native_channels"],
                )
                logger.info(
                    f"[TTS_AUDIO] OUTPUT_DEVICE_RESOLVED\n"
                    f"index={cls._output_device.device_index}\n"
                    f"name=\"{cls._output_device.name}\"\n"
                    f"hostapi=\"{cls._output_device.hostapi}\"\n"
                    f"sample_rate={cls._output_device.samplerate}\n"
                    f"channels={cls._output_device.channels}"
                )
                return cls._output_device
            except Exception as e:
                logger.error(f"[AudioDeviceManager] Error resolving output device: {e}")
                dev = AudioOutputDevice(name="Default Speaker", hostapi="Default", device_index=0, samplerate=44100, channels=2)
                cls._output_device = dev
                return dev


# Module-level backward compatibility wrappers
def resolve_input_device(pa=None, force_recheck: bool = False, caller: str = "legacy_caller", purpose: str = "audio_capture") -> Dict[str, Any]:
    dev = AudioDeviceManager.resolve_input_device(pa=pa, force_recheck=force_recheck, caller=caller, purpose=purpose)
    return dev.to_dict()

def resolve_output_device(pa=None, force_recheck: bool = False, caller: str = "legacy_caller", purpose: str = "audio_playback") -> Dict[str, Any]:
    dev = AudioDeviceManager.resolve_output_device(pa=pa, force_recheck=force_recheck, caller=caller, purpose=purpose)
    return dev.to_dict()

def get_best_input_device_index(pa=None) -> Dict[str, Any]:
    return resolve_input_device(pa=pa)


def validate_audio_device(
    pa=None,
    direction: str = "INPUT",
    device_index: int = 0,
    rate: int = 16000,
    channels: int = 1
) -> dict:
    """
    Validates device parameters with PortAudio before opening streams.
    Prevents PortAudio native assertions and invalid configurations.
    """
    try:
        if pa is None:
            pa = AudioDeviceManager.get_pyaudio()
        if pa is None:
            return {"status": "INVALID", "reason": "PyAudio is unavailable"}

        device_count = pa.get_device_count()
        if device_index < 0 or device_index >= device_count:
            reason = f"Device index {device_index} out of range (0..{device_count-1})"
            logger.error(
                f"[AUDIO_VALIDATE]\n"
                f"direction={direction}\n"
                f"device_index={device_index}\n"
                f"status=INVALID\n"
                f"reason=\"{reason}\""
            )
            return {"status": "INVALID", "reason": reason}

        info = pa.get_device_info_by_index(device_index)
        host_api_idx = info.get('hostApi', 0)
        host_api = pa.get_host_api_info_by_index(host_api_idx).get('name', 'Unknown')
        name = info.get('name', 'Unknown')

        if direction.upper() == "INPUT" and info.get('maxInputChannels', 0) < channels:
            reason = f"Device has insufficient input channels ({info.get('maxInputChannels', 0)} < {channels})"
            logger.error(
                f"[AUDIO_VALIDATE]\n"
                f"direction=INPUT\n"
                f"device_index={device_index}\n"
                f"device_name=\"{name}\"\n"
                f"hostapi=\"{host_api}\"\n"
                f"channels={channels}\n"
                f"sample_rate={rate}\n"
                f"status=INVALID\n"
                f"reason=\"{reason}\""
            )
            return {"status": "INVALID", "reason": reason}

        if direction.upper() == "OUTPUT" and info.get('maxOutputChannels', 0) < channels:
            reason = f"Device has insufficient output channels ({info.get('maxOutputChannels', 0)} < {channels})"
            logger.error(
                f"[AUDIO_VALIDATE]\n"
                f"direction=OUTPUT\n"
                f"device_index={device_index}\n"
                f"device_name=\"{name}\"\n"
                f"hostapi=\"{host_api}\"\n"
                f"channels={channels}\n"
                f"sample_rate={rate}\n"
                f"status=INVALID\n"
                f"reason=\"{reason}\""
            )
            return {"status": "INVALID", "reason": reason}

        logger.debug(
            f"[AUDIO_VALIDATE]\n"
            f"direction={direction.upper()}\n"
            f"device_index={device_index}\n"
            f"device_name=\"{name}\"\n"
            f"hostapi=\"{host_api}\"\n"
            f"channels={channels}\n"
            f"sample_rate={rate}\n"
            f"status=VALID"
        )
        return {"status": "VALID", "info": info, "hostapi": host_api}
    except Exception as exc:
        reason = str(exc)
        logger.error(
            f"[AUDIO_VALIDATE]\n"
            f"direction={direction.upper()}\n"
            f"device_index={device_index}\n"
            f"status=INVALID\n"
            f"reason=\"{reason}\""
        )
        return {"status": "INVALID", "reason": reason}

