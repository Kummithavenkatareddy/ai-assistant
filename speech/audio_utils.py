import numpy as np
import scipy.signal
from logs.logger import logger

def convert_to_mono(audio: np.ndarray) -> np.ndarray:
    """Converts multi-channel audio to mono by averaging channels."""
    if audio.ndim > 1:
        logger.info(f"Converting {audio.ndim}-channel audio to mono.")
        return np.mean(audio, axis=1)
    return audio

def resample_audio(audio: np.ndarray, orig_sr: int, target_sr: int = 16000) -> np.ndarray:
    """Resamples audio to target_sr using scipy.signal."""
    if orig_sr == target_sr:
        return audio
    logger.info(f"Resampling audio from {orig_sr}Hz to {target_sr}Hz.")
    num_samples = int(len(audio) * target_sr / orig_sr)
    if num_samples == 0:
        return np.array([], dtype=np.float32)
    # Ensure float32 return type
    resampled = scipy.signal.resample(audio, num_samples)
    return resampled.astype(np.float32)

def normalize_audio(audio: np.ndarray, target_peak: float = 0.9) -> np.ndarray:
    """Peak-normalizes the audio to target_peak."""
    max_peak = np.max(np.abs(audio))
    if max_peak > 1e-5:
        logger.debug(f"Normalizing audio: peak was {max_peak:.4f}, target is {target_peak:.4f}")
        return audio * (target_peak / max_peak)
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
            logger.info("VAD detected no speech segments during trimming. Returning empty audio.")
            return np.array([], dtype=np.float32)
        
        clean_tensor = collect_chunks(timestamps, tensor_audio)
        if hasattr(clean_tensor, 'numpy'):
            clean_audio = clean_tensor.numpy()
        else:
            clean_audio = np.array(clean_tensor, dtype=np.float32)
        logger.info(f"Trimmed silence: reduced length from {len(audio)/sampling_rate:.2f}s to {len(clean_audio)/sampling_rate:.2f}s.")
        return clean_audio
    except Exception as e:
        logger.error(f"Error trimming silence: {e}")
        return audio

def get_best_input_device_index(pa) -> dict:
    """
    Scans the available audio input devices and selects the most optimal one.
    On Windows, prefers WASAPI (hostApi containing 'WASAPI') over DirectSound/MME
    because DirectSound on Intel Smart Sound mic arrays often returns digital noise
    instead of real speech audio.

    Returns a dict with:
        index: int - device index
        native_rate: int - device's native sample rate
        native_channels: int - device's native channel count
    """
    try:
        from config.settings import load_settings
        settings = load_settings()
        # Allow hardcoding a specific index in settings.json if needed
        configured_index = settings.get("audio", {}).get("input_device_index")
        if configured_index is not None:
            logger.info(f"[Audio] Using configured input device index: {configured_index}")
            info = pa.get_device_info_by_index(int(configured_index))
            return {
                "index": int(configured_index),
                "native_rate": int(info.get("defaultSampleRate", 16000)),
                "native_channels": int(info.get("maxInputChannels", 1)),
            }
    except Exception as e:
        logger.warning(f"[Audio] Failed to load input_device_index from settings: {e}")

    try:
        default_info = pa.get_default_input_device_info()
        default_index = default_info.get('index', 0)
        default_name = default_info.get('name', '')
    except Exception as e:
        logger.error(f"[Audio] Failed to query default input device: {e}")
        return {"index": 0, "native_rate": 16000, "native_channels": 1}

    logger.info(f"[Audio] System default input device: '{default_name}' (Index {default_index})")

    # On Windows, try to find a WASAPI (non-loopback) device matching the default mic name.
    # WASAPI provides the most reliable audio capture on modern Windows systems.
    import sys
    if sys.platform == "win32":
        clean_default = default_name.replace('\x00', '').replace('\ufffd', '').strip()
        prefix = clean_default[:20].lower()

        # Priority: WASAPI > DirectSound > MME
        wasapi_candidate = None
        for i in range(pa.get_device_count()):
            try:
                info = pa.get_device_info_by_index(i)
                if info.get('maxInputChannels', 0) <= 0:
                    continue
                name = info.get('name', '')
                if 'Loopback' in name:
                    continue
                host_api = pa.get_host_api_info_by_index(info.get('hostApi', 0))
                host_name = host_api.get('name', '')
                if 'WASAPI' in host_name and name.lower().replace('\x00', '').replace('\ufffd', '')[:20].startswith(prefix[:15]):
                    wasapi_candidate = {
                        "index": i,
                        "native_rate": int(info.get("defaultSampleRate", 48000)),
                        "native_channels": int(info.get("maxInputChannels", 1)),
                    }
                    logger.info(f"[Audio] Found WASAPI input device: '{name}' (Index {i}, Rate: {wasapi_candidate['native_rate']}Hz, Ch: {wasapi_candidate['native_channels']})")
                    break
            except Exception:
                continue

        if wasapi_candidate:
            logger.info(f"[Audio] Selected WASAPI device [{wasapi_candidate['index']}] for best audio quality")
            return wasapi_candidate

    # Fallback to system default
    return {
        "index": default_index,
        "native_rate": int(default_info.get("defaultSampleRate", 16000)),
        "native_channels": int(default_info.get("maxInputChannels", 1)),
    }
