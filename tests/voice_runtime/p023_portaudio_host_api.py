"""P0.23 isolated PortAudio host API/device comparison."""

from __future__ import annotations

import argparse
import math
import platform
import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "P0.23_PORTAUDIO_HOST_API_REPORT.md"
TARGET = "Speaker (Realtek(R) Audio)"


def log(section: str, **values: Any) -> None:
    print(f"[P023][{section}]")
    for key, value in values.items():
        print(f"{key}={value}")


def signal(sample_rate: int) -> bytes:
    frames = sample_rate
    axis = np.arange(frames, dtype=np.float64) / sample_rate
    mono = (0.75 * np.sin(2 * math.pi * 523.25 * axis)).astype(np.float32)
    stereo = np.column_stack((mono, mono))
    return (np.clip(stereo, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def ask_heard(label: str, interactive: bool) -> str:
    if not interactive:
        return "UNKNOWN"
    answer = input(f"{label} HEARD=YES/NO? [y/N] ").strip().lower()
    return "YES" if answer in {"y", "yes"} else "NO"


def enumerate_audio() -> tuple[Any, List[Dict[str, Any]], List[Dict[str, Any]]]:
    import pyaudio

    pa = pyaudio.PyAudio()
    host_apis: List[Dict[str, Any]] = []
    for host_index in range(pa.get_host_api_count()):
        info = pa.get_host_api_info_by_index(host_index)
        item = {"index": host_index, "name": info.get("name", "UNKNOWN"),
                "type": info.get("type", "UNKNOWN"), "device_count": info.get("deviceCount", 0),
                "default_input_device": info.get("defaultInputDevice", -1),
                "default_output_device": info.get("defaultOutputDevice", -1)}
        host_apis.append(item)
        log("HOST_API", **item)

    realtek: List[Dict[str, Any]] = []
    for device_index in range(pa.get_device_count()):
        info = pa.get_device_info_by_index(device_index)
        if info.get("maxOutputChannels", 0) <= 0:
            continue
        name = str(info.get("name", ""))
        if "realtek" not in name.lower() or "speaker" not in name.lower():
            continue
        host = pa.get_host_api_info_by_index(info["hostApi"])
        item = {"host_api": host.get("name", "UNKNOWN"), "host_index": info["hostApi"],
                "device_index": device_index, "device_name": name,
                "max_output_channels": info.get("maxOutputChannels", 0),
                "default_sample_rate": info.get("defaultSampleRate", "UNKNOWN")}
        realtek.append(item)
        log("REALTEK_DEVICE", **item)
    return pa, host_apis, realtek


def stream_state(stream: Any) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, accessor in (("active", "is_active"), ("stopped", "is_stopped"),
                          ("time", "get_time"), ("write_available", "get_write_available"),
                          ("latency", "get_output_latency")):
        try:
            result[key] = getattr(stream, accessor)()
        except Exception as exc:
            result[key] = f"UNKNOWN({exc})"
    return result


def run_test(pa: Any, device: Dict[str, Any], sample_rate: int, interactive: bool) -> Dict[str, Any]:
    import pyaudio

    label = f"{device['host_api']} {sample_rate}Hz"
    payload = signal(sample_rate)
    result: Dict[str, Any] = {"test": label, "host_api": device["host_api"],
                              "device": device["device_name"], "device_index": device["device_index"],
                              "sample_rate": sample_rate, "channels": 2,
                              "open": "FAIL", "start": "FAIL", "write": "FAIL",
                              "drain": "FAIL", "stop": "FAIL", "close": "FAIL", "physical": "UNKNOWN"}
    stream = None
    try:
        log("TEST", phase="OPEN_BEGIN", test=label, device_index=device["device_index"],
            host_api=device["host_api"], sample_rate=sample_rate, channels=2,
            frames=sample_rate, bytes=len(payload))
        stream = pa.open(format=pyaudio.paInt16, channels=2, rate=sample_rate, output=True,
                         output_device_index=device["device_index"], frames_per_buffer=1024)
        result["open"] = "PASS"
        log("TEST", phase="OPEN_END", test=label, stream_type=type(stream), stream_repr=repr(stream), **stream_state(stream))
        stream.start_stream()
        result["start"] = "PASS"
        log("TEST", phase="START", test=label, **stream_state(stream))
        write_begin = time.monotonic()
        for offset in range(0, len(payload), 4096):
            stream.write(payload[offset:offset + 4096])
        result["write"] = "PASS"
        log("TEST", phase="WRITE", test=label, bytes_requested=len(payload), bytes_written=len(payload),
            frames_requested=sample_rate, frames_written=sample_rate, **stream_state(stream))
        deadline = write_begin + 1.0 + 0.10
        while time.monotonic() < deadline:
            time.sleep(0.02)
        result["drain"] = "PASS"
        log("TEST", phase="DRAIN", test=label, **stream_state(stream))
        stream.stop_stream()
        result["stop"] = "PASS"
        log("TEST", phase="STOP", test=label, **stream_state(stream))
        stream.close()
        result["close"] = "PASS"
        log("TEST", phase="CLOSE", test=label)
        result["physical"] = ask_heard(label, interactive)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        log("TEST", phase="ERROR", test=label, error=result["error"])
    finally:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
    return result


def write_report(host_apis: List[Dict[str, Any]], devices: List[Dict[str, Any]], tests: List[Dict[str, Any]]) -> None:
    lines = ["# P0.23 PortAudio Host API Report", "", "Generated without running `main.py` or Sam runtime components.", "",
             "```text", "P0.23 PORTAUDIO HOST API REPORT", "================================", "", "AVAILABLE_HOST_APIS:", ""]
    for index, item in enumerate(host_apis, 1):
        lines.extend([f"{index}.", f"NAME: {item['name']}", f"TYPE: {item['type']}",
                      f"DEFAULT_OUTPUT: {item['default_output_device']}", ""])
    lines.append("REALTEK DEVICES:")
    for device in devices:
        lines.extend(["", f"HOST_API: {device['host_api']}", f"DEVICE_INDEX: {device['device_index']}",
                      f"DEVICE_NAME: {device['device_name']}", f"MAX_OUTPUT_CHANNELS: {device['max_output_channels']}",
                      f"DEFAULT_SAMPLE_RATE: {device['default_sample_rate']}"])
    lines.extend(["", "TEST RESULTS:"])
    for item in tests:
        lines.extend(["", f"TEST: {item['test']}", f"HOST_API: {item['host_api']}", f"DEVICE: {item['device']}",
                      f"SAMPLE_RATE: {item['sample_rate']}", f"CHANNELS: {item['channels']}",
                      f"PORTAUDIO_OPEN: {item['open']}", f"PORTAUDIO_START: {item['start']}",
                      f"PORTAUDIO_WRITE: {item['write']}", f"PORTAUDIO_DRAIN: {item['drain']}",
                      f"PORTAUDIO_STOP: {item['stop']}", f"PORTAUDIO_CLOSE: {item['close']}",
                      f"PHYSICAL_AUDIO: {item['physical']}"])
    lines.extend(["", "48000 HZ RESULTS:"])
    for item in [item for item in tests if item["sample_rate"] == 48000]:
        lines.extend(["", f"TEST: {item['test']}", f"HOST_API: {item['host_api']}", f"DEVICE: {item['device']}",
                      f"SAMPLE_RATE: {item['sample_rate']}", f"CHANNELS: {item['channels']}",
                      f"PORTAUDIO_OPEN: {item['open']}", f"PORTAUDIO_START: {item['start']}",
                      f"PORTAUDIO_WRITE: {item['write']}", f"PORTAUDIO_DRAIN: {item['drain']}",
                      f"PORTAUDIO_STOP: {item['stop']}", f"PORTAUDIO_CLOSE: {item['close']}",
                      f"PHYSICAL_AUDIO: {item['physical']}"])
    names = {item["name"].lower() for item in host_apis}
    direct = next((item for item in tests if "directsound" in item["host_api"].lower()), None)
    wasapi = any("wasapi" in name for name in names)
    other = any("directsound" not in name and "wasapi" not in name for name in names)
    wasapi_heard = any("wasapi" in item["host_api"].lower() and item["physical"] == "YES" for item in tests)
    other_heard = any("directsound" not in item["host_api"].lower()
                      and "wasapi" not in item["host_api"].lower()
                      and item["physical"] == "YES" for item in tests)
    lines.extend(["", "FINAL DIAGNOSIS:", "", f"DIRECTSOUND_WORKS_PHYSICALLY: {'YES' if direct and direct['physical'] == 'YES' else 'NO'}",
                  f"WASAPI_AVAILABLE: {'YES' if wasapi else 'NO'}",
                  f"WASAPI_WORKS_PHYSICALLY: {'YES' if wasapi_heard else 'NO' if wasapi else 'UNKNOWN'}",
                  f"OTHER_HOST_API_AVAILABLE: {'YES' if other else 'NO'}",
                  f"OTHER_HOST_API_WORKS_PHYSICALLY: {'YES' if other_heard else 'NO' if other else 'UNKNOWN'}", "```"])
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("REPORT", path=REPORT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--non-interactive", action="store_true", help="leave physical results UNKNOWN")
    args = parser.parse_args()
    if platform.system() != "Windows":
        raise SystemExit("P0.23 requires Windows")
    pa, host_apis, devices = enumerate_audio()
    tests: List[Dict[str, Any]] = []
    try:
        for sample_rate in (24000, 48000):
            for device in devices:
                tests.append(run_test(pa, device, sample_rate, not args.non_interactive))
    finally:
        pa.terminate()
    write_report(host_apis, devices, tests)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())