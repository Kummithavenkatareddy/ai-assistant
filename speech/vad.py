import numpy as np
import torch
from silero_vad import load_silero_vad, VADIterator, get_speech_timestamps, collect_chunks
from logs.logger import logger

class SileroVADDetector:
    """Wrapper for Silero VAD to detect speech start/end and extract active speech."""
    def __init__(self, threshold: float = 0.5, sampling_rate: int = 16000, min_silence_duration_ms: int = 800, speech_pad_ms: int = 400, min_speech_duration_ms: int = 250):
        self.sampling_rate = sampling_rate
        self.threshold = threshold
        self.min_silence_duration_ms = min_silence_duration_ms
        self.speech_pad_ms = speech_pad_ms
        self.min_speech_duration_ms = min_speech_duration_ms
        try:
            self.model = load_silero_vad()
            self.iterator = VADIterator(
                self.model,
                threshold=threshold,
                sampling_rate=sampling_rate,
                min_silence_duration_ms=min_silence_duration_ms,
                speech_pad_ms=speech_pad_ms
            )
        except Exception as e:
            logger.error(f"Failed to load Silero VAD model: {e}")
            self.model = None
            self.iterator = None

    def reset(self):
        """Reset VAD iterator state."""
        if self.iterator:
            try:
                self.iterator.reset_states()
            except Exception as e:
                logger.error(f"Error resetting VAD states: {e}")

    def process_chunk(self, chunk: np.ndarray) -> dict:
        """
        Process a 1D float32 audio chunk (normalized to [-1.0, 1.0]).
        Returns dict containing 'start' or 'end' if state change detected, else None.
        """
        if not self.iterator:
            return None
        try:
            # Convert numpy array to torch tensor
            tensor_chunk = torch.from_numpy(chunk)
            return self.iterator(tensor_chunk)
        except Exception as e:
            logger.error(f"Error during VAD processing: {e}")
            return None

    def get_speech_segments(self, audio: np.ndarray) -> np.ndarray:
        """
        Extract active speech segments and filter out silence/background noise.
        """
        if self.model is None or len(audio) == 0:
            return audio
        try:
            tensor_audio = torch.from_numpy(audio)
            timestamps = get_speech_timestamps(
                tensor_audio,
                self.model,
                sampling_rate=self.sampling_rate,
                threshold=self.threshold,
                min_speech_duration_ms=self.min_speech_duration_ms,
                min_silence_duration_ms=self.min_silence_duration_ms,
                speech_pad_ms=self.speech_pad_ms
            )
            if not timestamps:
                return np.array([], dtype=np.float32)
            
            clean_tensor = collect_chunks(timestamps, tensor_audio)
            return clean_tensor.numpy()
        except Exception as e:
            logger.error(f"Error extracting speech segments: {e}")
            return audio
