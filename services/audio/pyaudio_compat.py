"""
PyAudio compatibility layer for Sam Voice Runtime.
Transparently imports and aliases PyAudioWPatch as pyaudio on Windows platforms
where standard PyAudio wheels are not natively installed.
"""

import sys

try:
    import pyaudio
except ImportError:
    try:
        import pyaudiowpatch as pyaudio  # type: ignore
        sys.modules["pyaudio"] = pyaudio
    except ImportError:
        pyaudio = None  # type: ignore

__all__ = ["pyaudio"]
