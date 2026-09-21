"""
UI State Models and Reactive Store.
"""

from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List


@dataclass
class UIState:
    system_state: str = "IDLE"
    last_command: str = ""
    last_spoken_text: str = ""
    tts_state: str = "IDLE"
    speech_input_state: str = "IDLE"
    mic_level: float = 0.0
    mic_active: bool = False
    cpu_percent: float = 0.0
    ram_percent: float = 0.0
    battery_percent: float = 100.0
    active_tasks: List[Dict[str, Any]] = field(default_factory=list)
    pending_confirmation: Optional[Dict[str, Any]] = None
    audio_output_device: str = "Speaker (Realtek(R) Audio)"
    audio_input_device: str = "Default Microphone"
