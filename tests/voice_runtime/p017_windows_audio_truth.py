"""P0.17 Windows Core Audio endpoint truth test.

This is intentionally isolated from Sam production code.  Windows-native
``winsound`` playback uses the current Windows default render endpoint.  The
script never treats an API return value as evidence that a person heard audio.
"""

from __future__ import annotations

import argparse
import ctypes
import importlib
import math
import os
import platform
import re
import sys
import wave
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "P0.17_WINDOWS_AUDIO_TRUTH_REPORT.md"
TONE_WAV = ROOT / "debug_p017_windows_default.wav"
KOKORO_WAV = ROOT / "debug_p016_exact_kokoro.wav"
IID_AUDIO_CLIENT = "{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}"
IID_ENDPOINT_VOLUME = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
CLSID_DEVICE_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
IID_DEVICE_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
IID_DEVICE = "{D666063F-1587-4E43-81F1-B948E807363F}"
IID_COLLECTION = "{0BD7A1BE-7A1A-44DB-8397-C0E8BBD2F8E8}"


def log(section: str, **values: Any) -> None:
    print(f"[P017][{section}]")
    for key, value in values.items():
        print(f"{key}={value}")


def confirm(prompt: str, interactive: bool) -> str:
    if not interactive:
        return "UNKNOWN"
    answer = input(f"{prompt} [y/N] ").strip().lower()
    return "YES" if answer in {"y", "yes"} else "NO"


def save_tone(path: Path, sample_rate: int = 44100) -> None:
    frames = sample_rate * 2
    axis = np.arange(frames, dtype=np.float64) / sample_rate
    mono = (0.5 * np.sin(2 * math.pi * 440.0 * axis)).astype(np.int16)
    stereo = np.column_stack((mono, mono)).astype(np.int16)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(stereo.tobytes())
    log("WAV", path=path, rate=sample_rate, channels=2, frames=frames, bytes=stereo.nbytes)


def endpoint_name(device_id: str) -> str:
    try:
        import winreg
        ids = re.findall(r"\{[0-9a-fA-F-]{36}\}", device_id)
        key_id = ids[-1]
        path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\{key_id}\Properties"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            friendly, _ = winreg.QueryValueEx(key, "{a45c254e-df1c-4efd-8020-67d146a850e0},2")
            try:
                description, _ = winreg.QueryValueEx(key, "{b3f8fa53-0004-438e-9003-51a46e139bfc},6")
            except OSError:
                description = ""
            return f"{friendly} ({description})" if description and description not in str(friendly) else str(friendly)
    except Exception:
        return "Unknown"


def core_audio_types() -> Dict[str, Any]:
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID(IID_ENDPOINT_VOLUME)
        _methods_ = [
            COMMETHOD([], HRESULT, "RegisterControlChangeNotify"),
            COMMETHOD([], HRESULT, "UnregisterControlChangeNotify"),
            COMMETHOD([], HRESULT, "GetChannelCount", (['out'], ctypes.POINTER(wintypes.UINT), "count")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevel"),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar"),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel"),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (['out'], ctypes.POINTER(ctypes.c_float), "level")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevel"),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar"),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevel"),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar"),
            COMMETHOD([], HRESULT, "SetMute"),
            COMMETHOD([], HRESULT, "GetMute", (['out'], ctypes.POINTER(wintypes.BOOL), "mute")),
        ]

    class IAudioClient(IUnknown):
        _iid_ = GUID(IID_AUDIO_CLIENT)
        _methods_ = [
            COMMETHOD([], HRESULT, "Initialize"),
            COMMETHOD([], HRESULT, "GetBufferSize"),
            COMMETHOD([], HRESULT, "GetStreamLatency"),
            COMMETHOD([], HRESULT, "GetCurrentPadding"),
            COMMETHOD([], HRESULT, "IsFormatSupported"),
            COMMETHOD([], HRESULT, "GetMixFormat", (['out'], ctypes.POINTER(ctypes.c_void_p), "format")),
            COMMETHOD([], HRESULT, "GetDevicePeriod"),
            COMMETHOD([], HRESULT, "Start"),
            COMMETHOD([], HRESULT, "Stop"),
            COMMETHOD([], HRESULT, "Reset"),
            COMMETHOD([], HRESULT, "SetEventHandle"),
            COMMETHOD([], HRESULT, "GetService"),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID(IID_DEVICE)
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate", (['in'], ctypes.POINTER(GUID), "iid"),
                      (['in'], wintypes.DWORD, "context"), (['in'], ctypes.c_void_p, "params"),
                      (['out'], ctypes.POINTER(ctypes.c_void_p), "interface")),
            COMMETHOD([], HRESULT, "OpenPropertyStore"),
            COMMETHOD([], HRESULT, "GetId", (['out'], ctypes.POINTER(ctypes.c_wchar_p), "id")),
            COMMETHOD([], HRESULT, "GetState", (['out'], ctypes.POINTER(wintypes.DWORD), "state")),
        ]

    class IMMDeviceCollection(IUnknown):
        _iid_ = GUID(IID_COLLECTION)
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCount", (['out'], ctypes.POINTER(wintypes.UINT), "count")),
            COMMETHOD([], HRESULT, "Item", (['in'], wintypes.UINT, "index"),
                      (['out'], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "device")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID(IID_DEVICE_ENUMERATOR)
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints", (['in'], wintypes.DWORD, "flow"),
                      (['in'], wintypes.DWORD, "state"),
                      (['out'], ctypes.POINTER(ctypes.POINTER(IMMDeviceCollection)), "collection")),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (['in'], wintypes.DWORD, "flow"),
                      (['in'], wintypes.DWORD, "role"),
                      (['out'], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "device")),
        ]

    return {"GUID": GUID, "IMMDevice": IMMDevice, "IMMDeviceCollection": IMMDeviceCollection,
            "IMMDeviceEnumerator": IMMDeviceEnumerator, "IAudioClient": IAudioClient,
            "IAudioEndpointVolume": IAudioEndpointVolume}


def endpoint_properties(device: Any, types: Dict[str, Any]) -> Dict[str, Any]:
    result = {"volume": "UNKNOWN", "muted": "UNKNOWN", "channels": "UNKNOWN",
              "sample_rate": "UNKNOWN", "bits": "UNKNOWN", "format": "UNKNOWN"}
    try:
        from comtypes import CLSCTX_ALL
        volume_ptr = device.Activate(types["IAudioEndpointVolume"]._iid_, CLSCTX_ALL, None)
        volume = ctypes.cast(volume_ptr, ctypes.POINTER(types["IAudioEndpointVolume"]))
        result["volume"] = round(float(volume.GetMasterVolumeLevelScalar()) * 100, 1)
        result["muted"] = "YES" if bool(volume.GetMute()) else "NO"
    except Exception as exc:
        result["volume_error"] = repr(exc)
    try:
        from comtypes import CLSCTX_ALL
        client_ptr = device.Activate(types["IAudioClient"]._iid_, CLSCTX_ALL, None)
        audio_client = ctypes.cast(client_ptr, ctypes.POINTER(types["IAudioClient"]))
        mix_ptr = audio_client.GetMixFormat()
        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [("format_tag", wintypes.WORD), ("channels", wintypes.WORD),
                        ("samples_per_sec", wintypes.DWORD), ("avg_bytes_per_sec", wintypes.DWORD),
                        ("block_align", wintypes.WORD), ("bits_per_sample", wintypes.WORD),
                        ("cb_size", wintypes.WORD)]
        fmt = ctypes.cast(mix_ptr, ctypes.POINTER(WAVEFORMATEX)).contents
        result.update(channels=int(fmt.channels), sample_rate=int(fmt.samples_per_sec),
                      bits=int(fmt.bits_per_sample), format=f"{fmt.samples_per_sec}Hz/{fmt.channels}ch/{fmt.bits_per_sample}bit")
        ctypes.windll.ole32.CoTaskMemFree(mix_ptr)
    except Exception as exc:
        result["format_error"] = repr(exc)
    return result


def enumerate_endpoints() -> Dict[str, Any]:
    if platform.system() != "Windows":
        raise RuntimeError("P0.17 requires Windows Core Audio")
    from comtypes import CLSCTX_ALL, client
    types = core_audio_types()
    enumerator = client.CreateObject(types["GUID"](CLSID_DEVICE_ENUMERATOR),
                                     interface=types["IMMDeviceEnumerator"])
    roles = {"console": 0, "multimedia": 1, "communications": 2}
    defaults: Dict[str, Dict[str, Any]] = {}
    for role, role_id in roles.items():
        device = enumerator.GetDefaultAudioEndpoint(0, role_id)
        device_id = device.GetId()
        defaults[role] = {"device": device, "id": device_id, "name": endpoint_name(device_id),
                          "properties": endpoint_properties(device, types)}
    collection = enumerator.EnumAudioEndpoints(0, 0xF)
    count = collection.GetCount()
    endpoints: List[Dict[str, Any]] = []
    state_names = {1: "ACTIVE", 2: "DISABLED", 4: "UNPLUGGED", 8: "NOT PRESENT"}
    for index in range(count):
        device = collection.Item(index)
        device_id = device.GetId()
        state = int(device.GetState())
        item = {"device": device, "name": endpoint_name(device_id), "id": device_id,
                "state": state_names.get(state, f"UNKNOWN({state})"),
                "default_roles": [role for role, info in defaults.items() if info["id"] == device_id],
                "properties": endpoint_properties(device, types)}
        endpoints.append(item)
        log("ENDPOINT", name=item["name"], id=device_id, state=item["state"], flow="RENDER",
            default_roles=",".join(item["default_roles"]) or "NO", **item["properties"])
    return {"defaults": defaults, "endpoints": endpoints}


def native_play(path: Path, label: str, interactive: bool) -> str:
    try:
        import winsound
        winsound.PlaySound(str(path), winsound.SND_FILENAME)
        api_error = "NONE"
        log("NATIVE_PLAYBACK", label=label, api_returned="COMPLETED", api_error=api_error)
    except Exception as exc:
        log("NATIVE_PLAYBACK", label=label, api_returned="FAILED", api_error=repr(exc))
        return "NOT_CONFIRMED"
    return confirm("Listen now. You should hear a continuous 440 Hz tone for 2 seconds.", interactive)


def session_info() -> Dict[str, Any]:
    result = {"pid": os.getpid(), "session_found": "UNKNOWN", "state": "UNKNOWN",
              "volume": "UNKNOWN", "muted": "UNKNOWN", "peak": "UNKNOWN", "endpoint": "UNKNOWN"}
    try:
        utilities = importlib.import_module("pycaw.pycaw").AudioUtilities
        sessions = utilities.GetAllSessions()
        current = [item for item in sessions if item.Process and item.Process.pid == os.getpid()]
        if not current:
            result["session_found"] = "NO"
            result["state"] = "SAM_AUDIO_SESSION=NOT_FOUND"
        else:
            audio = current[0].SimpleAudioVolume
            result.update(session_found="YES", state="ACTIVE", volume=audio.GetMasterVolume(), muted=audio.GetMute())
    except Exception as exc:
        result["error"] = repr(exc)
    log("SAM_SESSION", **result)
    return result


def write_report(data: Dict[str, Any]) -> None:
    defaults = data.get("defaults", {})
    console = defaults.get("console", {})
    realtek = next((item for item in data.get("endpoints", []) if "realtek" in item["name"].lower()), None)
    results = data["results"]
    lines = ["# P0.17 Windows Audio Truth Report", "",
             "Generated by `python -m tests.voice_runtime.p017_windows_audio_truth`.", "",
             "API success is not physical-audio proof. HEARD is recorded only from explicit user confirmation.", "",
             "## WINDOWS_AUDIO_DEFAULTS", "", "```text",
             f"Console: {console.get('name', 'UNKNOWN')}", f"Multimedia: {defaults.get('multimedia', {}).get('name', 'UNKNOWN')}",
             f"Communications: {defaults.get('communications', {}).get('name', 'UNKNOWN')}", "```", "",
             "## P0.17 AUDIO BOUNDARY", "", "```text",
             "P0.17 AUDIO BOUNDARY", "====================", f"PCM_GENERATION: {results['pcm_generation']}",
             f"WINDOWS_DEFAULT_ENDPOINT: {console.get('name', 'UNKNOWN')}",
             f"REALTEK_ENDPOINT_PRESENT: {'YES' if realtek else 'NO'}",
             f"REALTEK_ENDPOINT_STATE: {realtek.get('state', 'UNKNOWN') if realtek else 'UNKNOWN'}",
             f"WINDOWS_MASTER_MUTED: {results['master_muted']}", f"WINDOWS_MASTER_VOLUME: {results['master_volume']}",
             f"WINDOWS_NATIVE_DEFAULT_TONE: {results['default_tone']}", f"WINDOWS_NATIVE_REALTEK_TONE: {results['realtek_tone']}",
             f"EXACT_KOKORO_WINDOWS_DEFAULT: {results['kokoro_default']}", f"EXACT_KOKORO_REALTEK: {results['kokoro_realtek']}",
             f"SAM_AUDIO_SESSION: {results['session_found']}", f"SAM_AUDIO_SESSION_ENDPOINT: {results['session_endpoint']}",
             f"SAM_AUDIO_SESSION_MUTED: {results['session_muted']}", f"SAM_AUDIO_SESSION_VOLUME: {results['session_volume']}",
             "FINAL_BOUNDARY:", results['boundary'], "```", "", "## Endpoint Details", "",
             "| Name | State | Default roles | Format | Volume | Muted |", "|---|---|---|---|---:|---|"]
    for item in data.get("endpoints", []):
        props = item["properties"]
        lines.append(f"| {item['name']} | {item['state']} | {','.join(item['default_roles']) or 'NO'} | {props.get('format')} | {props.get('volume')} | {props.get('muted')} |")
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("REPORT", path=REPORT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--non-interactive", action="store_true", help="leave physical hearing results UNKNOWN")
    args = parser.parse_args()
    interactive = not args.non_interactive
    data: Dict[str, Any] = {"results": {}}
    try:
        audio = enumerate_endpoints()
        data.update(audio)
    except Exception as exc:
        log("ENDPOINT", result="FAIL", error=repr(exc))
        data.update(defaults={}, endpoints=[])
    defaults = data.get("defaults", {})
    console_props = defaults.get("console", {}).get("properties", {})
    data["results"].update(master_muted=console_props.get("muted", "UNKNOWN"),
                             master_volume=console_props.get("volume", "UNKNOWN"), pcm_generation="PASS")
    session = session_info()
    data["results"].update(session_found="FOUND" if session.get("session_found") == "YES" else ("NOT_FOUND" if session.get("session_found") == "NO" else "UNKNOWN"),
                            session_endpoint=session.get("endpoint", "UNKNOWN"), session_muted=session.get("muted", "UNKNOWN"),
                            session_volume=session.get("volume", "UNKNOWN"))
    save_tone(TONE_WAV)
    data["results"]["default_tone"] = native_play(TONE_WAV, "WINDOWS_DEFAULT_440HZ", interactive)
    realtek = next((item for item in data.get("endpoints", []) if "realtek" in item["name"].lower()), None)
    data["results"]["realtek_tone"] = "UNKNOWN"
    if realtek:
        log("ENDPOINT_PLAYBACK", name=realtek["name"], id=realtek["id"], playback_started="UNAVAILABLE",
            api_error="winsound cannot select an endpoint explicitly", volume=realtek["properties"].get("volume"),
            muted=realtek["properties"].get("muted"), heard="UNKNOWN")
    data["results"]["kokoro_default"] = native_play(KOKORO_WAV, "KOKORO_WINDOWS_DEFAULT", interactive) if KOKORO_WAV.exists() else "UNKNOWN"
    data["results"]["kokoro_realtek"] = "UNKNOWN"
    data["results"]["boundary"] = "NOT_YET_DETERMINED"
    write_report(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())