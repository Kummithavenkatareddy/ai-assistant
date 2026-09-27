"""
Wake word detector for Sam.
Provides backward compatibility layer while delegating to SamWakeWordEngine.
"""

from services.wakeword.engine import WakeWordEngine, SamWakeWordEngine, SAMPLE_RATE, CHANNELS, SAMPLE_WIDTH, CHUNK_MS, CHUNK_SAMPLES

# Canonical WakeWordDetector is SamWakeWordEngine
class WakeWordDetector(SamWakeWordEngine):
    """Backward-compatible WakeWordDetector subclass of SamWakeWordEngine."""
    pass

__all__ = [
    "WakeWordEngine",
    "SamWakeWordEngine",
    "WakeWordDetector",
    "SAMPLE_RATE",
    "CHANNELS",
    "SAMPLE_WIDTH",
    "CHUNK_MS",
    "CHUNK_SAMPLES",
]
