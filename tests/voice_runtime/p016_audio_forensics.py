"""P0.16 isolated Windows audio forensic test.

This module deliberately does not start Sam, AudioRuntime, wake word, STT, or
the UI.  It synthesizes through the production TTSRuntime method, then uses
the resulting WAV bytes for every playback comparison.
"""

from __future__ import annotations

import argparse
import ctypes
import importlib
import json
import math
import os
import platform
import re
import sys
import time
import wave
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
EXACT_WAV = ROOT / "debug_p016_exact_kokoro.wav"
SINE_24K_WAV = ROOT / "debug_p016_sine.wav"
SINE_44K_WAV = ROOT / "debug_p016_sine_44100.wav"
REPORT = ROOT / "P0.16_AUDIO_FORENSIC_REPORT.md"
TEST_TEXT = "Hello. This is Sam."


def log(section: str, **values: Any) -> None:
    print(f"[P016][{section}]")
    for key, value in values.items():
        print(f"{key}={value}")


def pcm_stats(samples: np.ndarray, sample_rate: int, channels: int) -> Dict[str, Any]:
    values = np.asarray(samples)
    finite = values[np.isfinite(values)]
    rms = float(np.sqrt(np.mean(np.square(finite)))) if finite.size else 0.0
    peak = float(np.max(np.abs(finite))) if finite.size else 0.0
    return {
        "dtype": values.dtype,
        "shape": values.shape,
        "sample_rate": sample_rate,
        "channels": channels,
        "frames": int(values.shape[0]) if values.ndim else int(values.size),
        "bytes": int(values.nbytes),
        "duration": (values.shape[0] / sample_rate) if values.ndim and sample_rate else 0.0,
        "min": float(np.min(values)) if values.size else 0.0,
        "max": float(np.max(values)) if values.size else 0.0,
        "rms": rms,
        "peak": peak,
        "nonzero_ratio": float(np.count_nonzero(values) / values.size) if values.size else 0.0,
        "nan": int(np.isnan(values).sum()) if np.issubdtype(values.dtype, np.floating) else 0,
        "inf": int(np.isinf(values).sum()) if np.issubdtype(values.dtype, np.floating) else 0,
    }


def production_pcm(samples: np.ndarray) -> np.ndarray:
    """Mirror only AudioOutput's existing float/int16 and stereo conversion."""
    if samples.dtype in (np.float32, np.float64):
        peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
        gain = min(0.95 / max(peak, 1e-4), 2.5) if peak > 0 else 1.0
        converted = (np.clip(samples * gain, -1.0, 1.0) * 32767.0).astype(np.int16)
    else:
        converted = samples.astype(np.int16)
    if converted.ndim == 1:
        converted = np.column_stack((converted, converted))
    return np.ascontiguousarray(converted)


def save_wav(path: Path, pcm: np.ndarray, sample_rate: int) -> None:
    pcm = np.ascontiguousarray(pcm, dtype=np.int16)
    channels = pcm.shape[1] if pcm.ndim == 2 else 1
    frames = pcm.shape[0] if pcm.ndim else 0
    with wave.open(str(path), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(pcm.tobytes())
    log("WAV", path=path, sample_rate=sample_rate, channels=channels,
        frames=frames, bytes=pcm.nbytes)


def synthesize_exact() -> Tuple[np.ndarray, int]:
    from voice_runtime.tts_runtime import TTSRuntime

    runtime = TTSRuntime()
    try:
        raw, sample_rate = runtime.synthesize(TEST_TEXT)
        raw = np.asarray(raw)
        stats = pcm_stats(raw, sample_rate, 2)
        log("PCM", **stats)
        if not raw.size or not np.isfinite(raw).all() or not np.count_nonzero(raw):
            raise RuntimeError("production synthesis returned empty, non-finite, or silent PCM")
        converted = production_pcm(raw)
        save_wav(EXACT_WAV, converted, sample_rate)
        return converted, sample_rate
    finally:
        runtime.shutdown()


def sine(sample_rate: int, channels: int) -> np.ndarray:
    frames = sample_rate
    time_axis = np.arange(frames, dtype=np.float64) / sample_rate
    mono = (0.5 * np.sin(2 * math.pi * 523.25 * time_axis)).astype(np.float32)
    return np.ascontiguousarray(np.column_stack([mono] * channels).astype(np.float32))


def read_wav(path: Path) -> Tuple[bytes, int, int, int]:
    with wave.open(str(path), "rb") as source:
        channels = source.getnchannels()
        rate = source.getframerate()
        width = source.getsampwidth()
        frames = source.getnframes()
        return source.readframes(frames), rate, channels, width


def _stream_snapshot(stream: Any) -> Dict[str, Any]:
    values: Dict[str, Any] = {}
    for name in ("is_active", "is_stopped", "get_write_available", "get_cpu_load", "get_output_latency"):
        try:
            values[name] = getattr(stream, name)()
        except Exception as exc:
            values[name] = f"UNAVAILABLE: {exc}"
    return values


def portaudio_play(path: Path, host_api: str, label: str) -> str:
    try:
        import pyaudio
    except Exception as exc:
        log("PORTAUDIO", test=label, result="UNAVAILABLE", error=exc)
        return "UNAVAILABLE"

    pa = pyaudio.PyAudio()
    stream = None
    selected = None
    try:
        payload, rate, channels, width = read_wav(path)
        if width != 2:
            raise RuntimeError(f"expected int16 WAV, got sample width {width}")
        candidates = []
        for index in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(index)
            api = pa.get_host_api_info_by_index(info["hostApi"])["name"]
            if info.get("maxOutputChannels", 0) >= channels and host_api.lower() in api.lower():
                candidates.append((index, info, api))
        candidates.sort(key=lambda item: ("realtek" not in item[1]["name"].lower(), item[0]))
        if not candidates:
            raise RuntimeError(f"no {host_api} output with {channels} channels")
        index, info, api = candidates[0]
        selected = {"index": index, "name": info["name"], "host_api": api}
        log("PORTAUDIO_TARGET", test=label, **selected, rate=rate, channels=channels)
        stream = pa.open(format=pyaudio.paInt16, channels=channels, rate=rate,
                         output=True, output_device_index=index, frames_per_buffer=1024)
        log("PORTAUDIO", test=label, phase="OPEN", **_stream_snapshot(stream))
        stream.start_stream()
        log("PORTAUDIO", test=label, phase="START", **_stream_snapshot(stream))
        started = time.perf_counter()
        returned = 0
        for offset in range(0, len(payload), 4096):
            chunk = payload[offset:offset + 4096]
            stream.write(chunk)
            returned += len(chunk)
        log("PORTAUDIO", test=label, phase="AFTER_WRITE",
            requested_bytes=len(payload), returned_bytes=returned, **_stream_snapshot(stream))
        remaining = max(0.0, (len(payload) / (2 * channels * rate)) - (time.perf_counter() - started))
        deadline = time.perf_counter() + remaining + 0.15
        while time.perf_counter() < deadline:
            log("PORTAUDIO", test=label, phase="DURING_DRAIN", **_stream_snapshot(stream))
            time.sleep(0.1)
        log("PORTAUDIO", test=label, phase="BEFORE_CLOSE", **_stream_snapshot(stream))
        stream.stop_stream()
        stream.close()
        stream = None
        log("PORTAUDIO", test=label, phase="AFTER_CLOSE", result="COMPLETED")
        return "UNKNOWN"
    except Exception as exc:
        log("PORTAUDIO", test=label, result="FAIL", target=selected, error=repr(exc))
        return "FAIL"
    finally:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        pa.terminate()


def native_play(path: Path, label: str, interactive: bool) -> str:
    if platform.system() != "Windows":
        return "UNAVAILABLE"
    try:
        import winsound
        log("WINDOWS_NATIVE", test=label, phase="START", path=path)
        winsound.PlaySound(str(path), winsound.SND_FILENAME)
        result = confirm(label, interactive)
        log("WINDOWS_NATIVE", test=label, phase="COMPLETED", result=result)
        return result
    except Exception as exc:
        log("WINDOWS_NATIVE", test=label, result="FAIL", error=repr(exc))
        return "FAIL"


def confirm(label: str, interactive: bool) -> str:
    if not interactive:
        return "UNKNOWN"
    answer = input(f"Did you physically hear {label}? [y/N] ").strip().lower()
    return "PASS" if answer in {"y", "yes"} else "FAIL"


def endpoint_name(device_id: str) -> str:
    try:
        import winreg
        matches = re.findall(r"\{[0-9a-fA-F-]{36}\}", device_id)
        key_id = matches[-1] if matches else device_id.rsplit("\\", 1)[-1]
        path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\{key_id}\Properties"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            name, _ = winreg.QueryValueEx(key, "{a45c254e-df1c-4efd-8020-67d146a850e0},2")
            return str(name)
    except Exception:
        return "Unknown"


def windows_endpoints() -> List[Dict[str, Any]]:
    if platform.system() != "Windows":
        return [{"error": "Windows APIs unavailable on this platform"}]
    try:
        from comtypes import CLSCTX_ALL, GUID, IUnknown, COMMETHOD, HRESULT, client
        e_render = 0
        role_console = 0

        class IMMDevice(IUnknown):
            _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
            _methods_ = [COMMETHOD([], HRESULT, "Activate", (['in'], ctypes.POINTER(GUID), "iid"),
                                    (['in'], wintypes.DWORD, "context"), (['in'], ctypes.c_void_p, "params"),
                                    (['out'], ctypes.POINTER(ctypes.c_void_p), "interface")),
                         COMMETHOD([], HRESULT, "OpenPropertyStore", (['in'], wintypes.DWORD, "access"),
                                    (['out'], ctypes.POINTER(ctypes.c_void_p), "store")),
                         COMMETHOD([], HRESULT, "GetId", (['out'], ctypes.POINTER(ctypes.c_wchar_p), "value")),
                         COMMETHOD([], HRESULT, "GetState", (['out'], ctypes.POINTER(wintypes.DWORD), "value"))]

        class IMMDeviceCollection(IUnknown):
            _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-C0E8BBD2F8E8}")
            _methods_ = [COMMETHOD([], HRESULT, "GetCount", (['out'], ctypes.POINTER(wintypes.UINT), "count")),
                         COMMETHOD([], HRESULT, "Item", (['in'], wintypes.UINT, "index"),
                                  (['out'], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "device"))]

        class IMMDeviceEnumerator(IUnknown):
            _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
            _methods_ = [COMMETHOD([], HRESULT, "EnumAudioEndpoints", (['in'], wintypes.DWORD, "flow"),
                                    (['in'], wintypes.DWORD, "state"),
                                    (['out'], ctypes.POINTER(ctypes.POINTER(IMMDeviceCollection)), "collection")),
                         COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (['in'], wintypes.DWORD, "flow"),
                                    (['in'], wintypes.DWORD, "role"),
                                    (['out'], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "device"))]

        clsid = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        enumerator = client.CreateObject(clsid, interface=IMMDeviceEnumerator)
        default = enumerator.GetDefaultAudioEndpoint(e_render, role_console)
        default_id = default.GetId()
        collection = enumerator.EnumAudioEndpoints(e_render, 0xF)
        count = collection.GetCount()
        state_names = {1: "ACTIVE", 2: "DISABLED", 4: "UNPLUGGED", 8: "NOT PRESENT"}
        results = []
        for index in range(count):
            device = collection.Item(index)
            device_id = device.GetId()
            state = device.GetState()
            results.append({"friendly_name": endpoint_name(device_id), "device_id": device_id,
                            "state": state_names.get(int(state), f"UNKNOWN({state})"),
                            "default": device_id == default_id,
                            "sample_rate": "UNAVAILABLE", "channels": "UNAVAILABLE"})
        for item in results:
            log("WINDOWS_ENDPOINT", **item)
        return results
    except Exception as exc:
        log("WINDOWS_ENDPOINT", result="UNAVAILABLE", error=repr(exc))
        return [{"error": repr(exc)}]


def session_info() -> Dict[str, Any]:
    result = {"pid": os.getpid(), "process": Path(sys.executable).name,
              "endpoint": "UNAVAILABLE", "volume": "UNAVAILABLE", "mute": "UNAVAILABLE",
              "state": "UNAVAILABLE", "peak": "UNAVAILABLE"}
    try:
        AudioUtilities = importlib.import_module("pycaw.pycaw").AudioUtilities
        sessions = AudioUtilities.GetAllSessions()
        current = [session for session in sessions if session.Process and session.Process.pid == os.getpid()]
        if current:
            session = current[0]
            result.update(state="ACTIVE", endpoint="session endpoint", volume=session.SimpleAudioVolume.GetMasterVolume(),
                          mute=bool(session.SimpleAudioVolume.GetMute()))
        else:
            result["state"] = "NO_SESSION_FOUND"
    except Exception as exc:
        result["state"] = f"UNAVAILABLE: {exc}"
    log("AUDIO_SESSION", **result)
    return result


def endpoint_volume() -> Dict[str, Any]:
    result = {"mute": "UNAVAILABLE", "volume": "UNAVAILABLE"}
    try:
        AudioUtilities = importlib.import_module("pycaw.pycaw").AudioUtilities
        endpoint = AudioUtilities.GetSpeakers()
        volume = endpoint.EndpointVolume
        result["mute"] = bool(volume.GetMute())
        result["volume"] = float(volume.GetMasterVolumeLevelScalar())
    except Exception as exc:
        result["error"] = str(exc)
    log("WINDOWS_VOLUME", **result)
    return result


def write_report(results: Dict[str, Any]) -> None:
    table = [
        ("Exact Kokoro PCM valid", results.get("kokoro_valid", "FAIL")),
        ("Exact Kokoro WAV via Windows", results.get("exact_windows", "UNKNOWN")),
        ("Exact Kokoro WAV via DirectSound", results.get("exact_dsound", "UNKNOWN")),
        ("Exact Kokoro WAV via WASAPI", results.get("exact_wasapi", "UNKNOWN")),
        ("24kHz sine Windows", results.get("sine24_windows", "UNKNOWN")),
        ("24kHz sine DirectSound", results.get("sine24_dsound", "UNKNOWN")),
        ("24kHz sine WASAPI", results.get("sine24_wasapi", "UNKNOWN")),
        ("44.1kHz sine Windows", results.get("sine44_windows", "UNKNOWN")),
        ("44.1kHz sine DirectSound", results.get("sine44_dsound", "UNKNOWN")),
        ("44.1kHz sine WASAPI", results.get("sine44_wasapi", "UNKNOWN")),
        ("Mono", results.get("mono", "UNKNOWN")), ("Stereo", results.get("stereo", "UNKNOWN")),
        ("Windows endpoint active", results.get("endpoint_active", "UNKNOWN")),
        ("Windows endpoint muted", results.get("endpoint_muted", "UNKNOWN")),
        ("Default endpoint matches Realtek", results.get("default_realtek", "UNKNOWN")),
        ("Audio session active", results.get("session_active", "UNKNOWN")),
        ("Endpoint peak meter responds", results.get("peak_responds", "UNKNOWN")),
        ("Sam GUI TEST SPEAKER", "NOT RUN BY ISOLATED COMMAND"),
        ("Sam GUI TEST VOICE", "NOT RUN BY ISOLATED COMMAND"),
        ("Sam text -> TTS", "NOT RUN BY ISOLATED COMMAND"),
    ]
    lines = ["# P0.16 Audio Forensic Report", "", "Generated by `python -m tests.voice_runtime.p016_audio_forensics`.", "",
             "Physical playback is PASS only when the user confirms hearing it; PortAudio write success is not physical proof.", "",
             "| Test | Result |", "|------|--------|"]
    lines.extend(f"| {name} | {value} |" for name, value in table)
    lines.extend(["", "## Artifacts", f"- `{EXACT_WAV.name}`", f"- `{SINE_24K_WAV.name}`", f"- `{SINE_44K_WAV.name}`"])
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[P016][REPORT] path={REPORT}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--non-interactive", action="store_true", help="do not ask for physical hearing confirmation")
    args = parser.parse_args()
    interactive = not args.non_interactive
    results: Dict[str, Any] = {}
    session = session_info()
    volume = endpoint_volume()
    endpoints = windows_endpoints()
    results["session_active"] = "YES" if session.get("state") == "ACTIVE" else "UNKNOWN"
    results["peak_responds"] = "YES" if session.get("peak") not in {"UNAVAILABLE", "UNKNOWN"} else "UNKNOWN"
    results["endpoint_muted"] = "YES" if volume.get("mute") is True else ("NO" if volume.get("mute") is False else "UNKNOWN")
    active = [item for item in endpoints if item.get("state") == "ACTIVE"]
    results["endpoint_active"] = "PASS" if active else "FAIL"
    default_endpoint = next((item for item in endpoints if item.get("default")), None)
    results["default_realtek"] = "YES" if default_endpoint and "realtek" in default_endpoint.get("friendly_name", "").lower() else "NO"
    try:
        exact_pcm, exact_rate = synthesize_exact()
        results["kokoro_valid"] = "PASS"
    except Exception as exc:
        log("PCM", result="FAIL", error=repr(exc))
        results["kokoro_valid"] = "FAIL"
        write_report(results)
        return 1

    results["exact_windows"] = native_play(EXACT_WAV, "exact Kokoro WAV", interactive)
    results["exact_dsound"] = portaudio_play(EXACT_WAV, "directsound", "exact Kokoro WAV")
    results["exact_wasapi"] = portaudio_play(EXACT_WAV, "wasapi", "exact Kokoro WAV")

    save_wav(SINE_24K_WAV, production_pcm(sine(24000, 2)), 24000)
    save_wav(SINE_44K_WAV, production_pcm(sine(44100, 2)), 44100)
    results["sine24_windows"] = native_play(SINE_24K_WAV, "24kHz sine", interactive)
    results["sine24_dsound"] = portaudio_play(SINE_24K_WAV, "directsound", "24kHz sine")
    results["sine24_wasapi"] = portaudio_play(SINE_24K_WAV, "wasapi", "24kHz sine")
    results["sine44_windows"] = native_play(SINE_44K_WAV, "44.1kHz sine", interactive)
    results["sine44_dsound"] = portaudio_play(SINE_44K_WAV, "directsound", "44.1kHz sine")
    results["sine44_wasapi"] = portaudio_play(SINE_44K_WAV, "wasapi", "44.1kHz sine")
    variant_results = {"mono": [], "stereo": []}
    for rate in (24000, 44100):
        for channels in (1, 2):
            variant_path = ROOT / f"debug_p016_sine_{rate}_{'mono' if channels == 1 else 'stereo'}.wav"
            save_wav(variant_path, production_pcm(sine(rate, channels)), rate)
            variant = "mono" if channels == 1 else "stereo"
            variant_results[variant].append(native_play(variant_path, f"{rate}Hz {variant} sine", interactive))
            variant_results[variant].append(portaudio_play(variant_path, "directsound", f"{rate}Hz {variant} sine"))
            variant_results[variant].append(portaudio_play(variant_path, "wasapi", f"{rate}Hz {variant} sine"))
    results["mono"] = "PASS" if all(item == "PASS" for item in variant_results["mono"]) else "UNKNOWN"
    results["stereo"] = "PASS" if all(item == "PASS" for item in variant_results["stereo"]) else "UNKNOWN"
    write_report(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())