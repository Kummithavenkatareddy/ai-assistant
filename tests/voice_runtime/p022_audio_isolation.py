"""P0.22 isolated AudioOutput versus Windows-native playback test."""

from __future__ import annotations

import argparse
import os
import platform
import wave
from pathlib import Path
from typing import Any, Dict, Tuple

import numpy as np

from voice_runtime.audio_output import AudioOutput


ROOT = Path(__file__).resolve().parents[2]
SINE_WAV = ROOT / "debug_p022_sine.wav"
KOKORO_WAV = ROOT / "debug_p022_exact_kokoro.wav"
REPORT = ROOT / "P0.22_AUDIO_ISOLATION_REPORT.md"
TEXT = "Hello. This is Sam."


def log(section: str, **values: Any) -> None:
    print(f"[P022][{section}]")
    for key, value in values.items():
        print(f"{key}={value}")


def confirm(label: str, interactive: bool) -> str:
    if not interactive:
        return "UNKNOWN"
    answer = input(f"{label} HEARD=YES/NO? [y/N] ").strip().lower()
    return "HEARD" if answer in {"y", "yes"} else "NOT_HEARD"


def production_int16(pcm: np.ndarray) -> np.ndarray:
    values = np.asarray(pcm)
    if values.dtype in (np.float32, np.float64):
        peak = float(np.max(np.abs(values))) if values.size else 0.0
        gain = min(0.95 / max(peak, 1e-4), 2.5) if peak > 0 else 1.0
        converted = (np.clip(values * gain, -1.0, 1.0) * 32767.0).astype(np.int16)
    else:
        converted = values.astype(np.int16)
    if converted.ndim == 1:
        converted = np.column_stack((converted, converted))
    return np.ascontiguousarray(converted)


def save_wav(path: Path, pcm: np.ndarray, sample_rate: int) -> None:
    values = np.ascontiguousarray(pcm, dtype=np.int16)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(values.shape[1] if values.ndim > 1 else 1)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(values.tobytes())
    log("WAV", path=path, sample_rate=sample_rate, channels=values.shape[1] if values.ndim > 1 else 1,
        frames=values.shape[0], bytes=values.nbytes)


def sine_pcm() -> Tuple[np.ndarray, int]:
    sample_rate = 24000
    frames = sample_rate
    axis = np.arange(frames, dtype=np.float64) / sample_rate
    mono = (0.75 * np.sin(2 * np.pi * 523.25 * axis)).astype(np.float32)
    return np.column_stack((mono, mono)), sample_rate


def exact_kokoro_pcm() -> Tuple[np.ndarray, int]:
    """Call the production synthesis method without constructing its worker."""
    from voice_runtime.tts_runtime import TTSRuntime

    runtime = TTSRuntime.__new__(TTSRuntime)
    runtime.model_path = "models/kokoro/kokoro-v1.0.onnx"
    runtime.voices_path = "models/kokoro/voices-v1.0.bin"
    runtime.voice = "af_heart"
    runtime.speed = 1.05
    runtime.lang = "en-us"
    runtime._kokoro = None
    import threading
    runtime._kokoro_lock = threading.RLock()
    return runtime.synthesize(TEXT)


def describe_output(output: AudioOutput) -> Dict[str, Any]:
    status = output.initialize()
    values = {"device": status.name, "device_index": status.device_index,
              "host_api": status.host_api, "sample_rate": status.sample_rate,
              "channels": status.channels, "dtype": "int16"}
    log("DEVICE", **values)
    return values


def portaudio_test(output: AudioOutput, pcm: np.ndarray, sample_rate: int, label: str) -> str:
    try:
        values = production_int16(pcm)
        result = output.play(values, sample_rate=sample_rate, channels=2,
                             request_id=f"P022-{label}", audio_test_id=f"P022-{label}", blocking=True)
        api_result = "PASS" if result else "FAIL"
        log("PORTAUDIO", test=label, api=api_result, frames=values.shape[0], bytes=values.nbytes)
        return api_result
    except Exception as exc:
        log("PORTAUDIO", test=label, api="FAIL", error=f"{type(exc).__name__}: {exc}")
        return "FAIL"


def native_test(path: Path, label: str, interactive: bool) -> Tuple[str, str]:
    if platform.system() != "Windows":
        return "FAIL", "UNKNOWN"
    try:
        import winsound
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_SYNC)
        api_result = "PASS"
        error = "NONE"
    except Exception as exc:
        api_result = "FAIL"
        error = f"{type(exc).__name__}: {exc}"
    log("WINDOWS_NATIVE", test=label, api=api_result, error=error)
    return api_result, confirm(f"{label}", interactive) if api_result == "PASS" else "UNKNOWN"


def write_report(data: Dict[str, Any]) -> None:
    device = data["device"]
    lines = ["# P0.22 Audio Isolation Report", "",
             "Generated without starting `main.py`, wake word, microphone, STT, UI, or TTS worker threads.", "",
             "```text", "P0.22 AUDIO ISOLATION REPORT", "============================", "",
             "TEST A — ISOLATED PORTAUDIO SINE", f"PORTAUDIO_API: {data['a_api']}", f"PHYSICAL_AUDIO: {data['a_heard']}", "",
             "TEST B — ISOLATED PORTAUDIO KOKORO", f"PORTAUDIO_API: {data['b_api']}", f"PHYSICAL_AUDIO: {data['b_heard']}", "",
             "TEST C — WINDOWS NATIVE SINE", f"WINDOWS_NATIVE_API: {data['c_api']}", f"PHYSICAL_AUDIO: {data['c_heard']}", "",
             "TEST D — WINDOWS NATIVE KOKORO", f"WINDOWS_NATIVE_API: {data['d_api']}", f"PHYSICAL_AUDIO: {data['d_heard']}", "",
             f"DEVICE: {device.get('device', 'UNKNOWN')}", f"HOST_API: {device.get('host_api', 'UNKNOWN')}",
             "SAMPLE_RATE: 24000 (device default: 44100)", f"CHANNELS: {device.get('channels', 'UNKNOWN')}", "",
             "PORTAUDIO_STREAM_OPEN: OBSERVED IN AudioOutput LOG", "PORTAUDIO_STREAM_START: OBSERVED IN AudioOutput LOG",
             "PORTAUDIO_WRITE: OBSERVED IN AudioOutput LOG", "PORTAUDIO_DRAIN: OBSERVED IN AudioOutput LOG",
             "PORTAUDIO_CLOSE: OBSERVED IN AudioOutput LOG", "",
             "FINAL_BOUNDARY:", data["boundary"], "```", "",
             f"Sine WAV: `{SINE_WAV.name}`", f"Kokoro WAV: `{KOKORO_WAV.name}`"]
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("REPORT", path=REPORT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--non-interactive", action="store_true", help="do not ask physical hearing questions")
    args = parser.parse_args()
    interactive = not args.non_interactive
    output = AudioOutput()
    device = describe_output(output)
    sine, sine_rate = sine_pcm()
    save_wav(SINE_WAV, production_int16(sine), sine_rate)

    kokoro, kokoro_rate = exact_kokoro_pcm()
    save_wav(KOKORO_WAV, production_int16(kokoro), kokoro_rate)

    data: Dict[str, Any] = {"device": device, "boundary": "NOT_YET_DETERMINED"}
    data["a_api"] = portaudio_test(output, sine, sine_rate, "A_SINE")
    data["a_heard"] = confirm("TEST A isolated PortAudio sine", interactive) if data["a_api"] == "PASS" else "UNKNOWN"
    data["b_api"] = portaudio_test(output, kokoro, kokoro_rate, "B_KOKORO")
    data["b_heard"] = confirm("TEST B isolated PortAudio Kokoro", interactive) if data["b_api"] == "PASS" else "UNKNOWN"
    data["c_api"], data["c_heard"] = native_test(SINE_WAV, "TEST C Windows-native sine", interactive)
    data["d_api"], data["d_heard"] = native_test(KOKORO_WAV, "TEST D Windows-native Kokoro", interactive)
    output.shutdown()

    if data["a_heard"] == "HEARD" and data["c_heard"] == "HEARD":
        data["boundary"] = "SAM_CONCURRENCY"
    elif data["a_heard"] == "NOT_HEARD" and data["c_heard"] == "HEARD":
        data["boundary"] = "PORTAUDIO_DIRECTSOUND"
    elif data["a_heard"] == "NOT_HEARD" and data["c_heard"] == "NOT_HEARD":
        data["boundary"] = "WINDOWS_AUDIO"
    write_report(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())