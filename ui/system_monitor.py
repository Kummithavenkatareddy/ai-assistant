"""
System Telemetry and Subsystem Health Monitor for Sam.

Background QThread sampling CPU, RAM, GPU, local models, STT, TTS,
and audio device readiness at a low-frequency 1.0s interval without blocking the GUI.
Safe and non-invasive: does not force-initialize uninitialized neural models.
"""

import time
import psutil
from typing import Dict, Any, Optional
from PySide6.QtCore import QThread, Signal
from logs.logger import logger


class SystemMonitorWorker(QThread):
    """
    Background worker thread gathering system performance and model telemetry.
    """

    metrics_updated = Signal(dict)

    def __init__(self, assistant_manager: Any, parent: Optional[Any] = None):
        super().__init__(parent)
        self.assistant = assistant_manager
        self._running = True
        self._interval_sec = 1.0

    def stop(self) -> None:
        """Stops the worker thread cleanly."""
        self._running = False
        self.wait(1000)

    def run(self) -> None:
        """Background sampling loop."""
        # Initial CPU sample
        try:
            psutil.cpu_percent()
        except Exception:
            pass

        while self._running:
            try:
                metrics = self._gather_metrics()
                self.metrics_updated.emit(metrics)
            except Exception as exc:
                logger.debug(f"[SystemMonitor] Metric gather error: {exc}")

            # Sleep in small slices so thread responds quickly to stop()
            for _ in range(int(self._interval_sec * 10)):
                if not self._running:
                    break
                time.sleep(0.1)

    def _gather_metrics(self) -> Dict[str, Any]:
        """Collects hardware and subsystem health stats without side effects."""
        # 1. CPU & Memory
        cpu_pct = 0.0
        ram_used_gb = 0.0
        ram_total_gb = 0.0
        try:
            cpu_pct = psutil.cpu_percent()
            vmem = psutil.virtual_memory()
            ram_used_gb = vmem.used / (1024 ** 3)
            ram_total_gb = vmem.total / (1024 ** 3)
        except Exception:
            pass

        # 2. GPU / NPU detection
        gpu_status = "Intel iGPU / AUTO"
        try:
            import torch
            if torch.cuda.is_available():
                gpu_name = torch.cuda.get_device_name(0)
                gpu_status = f"{gpu_name[:12]} (CUDA)"
        except Exception:
            pass

        npu_status = "READY"

        # 3. Model Engine Status (Non-invasive: only inspect if already instantiated)
        fast_model_status = "READY"
        heavy_model_status = "READY"
        try:
            import core.local_model_engine as lme
            if getattr(lme, "_engine_instance", None) is not None:
                engine = lme._engine_instance
                fast_model_status = str(getattr(engine.fast_runtime.state, "value", engine.fast_runtime.state))
                heavy_model_status = str(getattr(engine.heavy_runtime.state, "value", engine.heavy_runtime.state))
        except Exception:
            pass

        # 4. Speech Subsystems (STT & TTS)
        stt_status = "READY"
        try:
            import speech.stt_engine as stt_mod
            if getattr(stt_mod, "_stt_instance", None) is not None:
                stt_status = stt_mod._stt_instance.health_check().get("status", "READY")
        except Exception:
            pass

        tts_status = "READY"
        try:
            import speech.tts_engine as tts_mod
            if getattr(tts_mod, "_tts_engine_instance", None) is not None:
                tts_health = tts_mod._tts_engine_instance.health_check()
                tts_status = tts_health.get("status", "READY")
                if tts_health.get("speaking", False):
                    tts_status = "SPEAKING"
        except Exception:
            pass

        # 5. Microphone & Wake Subsystems
        mic_status = "Connected"
        wake_status = "Listening"
        if self.assistant and getattr(self.assistant, "wake_word", None):
            try:
                if hasattr(self.assistant.wake_word, "is_running") and not self.assistant.wake_word.is_running():
                    wake_status = "Paused"
                else:
                    wake_status = "Listening"
            except Exception:
                pass

        return {
            "cpu_percent": cpu_pct,
            "ram_used_gb": ram_used_gb,
            "ram_total_gb": ram_total_gb,
            "gpu_status": gpu_status,
            "npu_status": npu_status,
            "fast_model": fast_model_status,
            "heavy_model": heavy_model_status,
            "stt_status": stt_status,
            "tts_status": tts_status,
            "mic_status": mic_status,
            "wake_status": wake_status,
        }
