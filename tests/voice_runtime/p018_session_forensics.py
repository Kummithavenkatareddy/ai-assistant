"""P0.18 Windows audio-session forensic test.

This module is diagnostic-only. It does not import or start Sam runtime
components. Windows-native playback is kept alive in a worker thread while
session state is sampled from the current process.
"""

from __future__ import annotations

import argparse
import ctypes
import importlib
import math
import os
import threading
import time
import wave
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from tests.voice_runtime.p017_windows_audio_truth import enumerate_endpoints


ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "P0.18_AUDIO_SESSION_FORENSICS_REPORT.md"
TONE_WAV = ROOT / "debug_p018_440hz.wav"
KOKORO_WAV = ROOT / "debug_p016_exact_kokoro.wav"


def log(section: str, **values: Any) -> None:
    print(f"[P018][{section}]")
    for key, value in values.items():
        print(f"{key}={value}")


def save_tone() -> None:
    rate = 48000
    frames = rate * 10
    axis = np.arange(frames, dtype=np.float64) / rate
    mono = (0.25 * np.sin(2 * math.pi * 440.0 * axis)).astype(np.int16)
    stereo = np.column_stack((mono, mono)).astype(np.int16)
    with wave.open(str(TONE_WAV), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(stereo.tobytes())
    log("WAV", path=TONE_WAV, frequency=440, seconds=10, sample_rate=rate,
        channels=2, dtype="int16", amplitude=0.25, frames=frames, bytes=stereo.nbytes)


def session_snapshot() -> List[Dict[str, Any]]:
    """Return pycaw session evidence, or explicit unknown evidence."""
    try:
        utilities = importlib.import_module("pycaw.pycaw").AudioUtilities
        sessions = utilities.GetAllSessions()
    except Exception as exc:
        return [{"pid": os.getpid(), "process": Path(__file__).name, "state": "UNKNOWN",
                 "volume": "UNKNOWN", "muted": "UNKNOWN", "peak": "UNKNOWN",
                 "endpoint": "UNKNOWN", "error": repr(exc)}]

    snapshots: List[Dict[str, Any]] = []
    for session in sessions:
        process = session.Process
        pid = process.pid if process else 0
        process_name = process.name() if process else "System Sounds"
        item: Dict[str, Any] = {"pid": pid, "process": process_name,
                                "state": "UNKNOWN", "volume": "UNKNOWN",
                                "muted": "UNKNOWN", "peak": "UNKNOWN", "endpoint": "UNKNOWN"}
        try:
            item["state"] = str(session._ctl.GetState())
        except Exception:
            pass
        try:
            item["volume"] = session.SimpleAudioVolume.GetMasterVolume()
            item["muted"] = "YES" if session.SimpleAudioVolume.GetMute() else "NO"
        except Exception:
            pass
        try:
            item["peak"] = float(session._ctl.GetPeakValue())
        except Exception:
            pass
        try:
            item["endpoint"] = session._ctl.GetSessionInstanceIdentifier()
        except Exception:
            pass
        snapshots.append(item)
    return snapshots


def poll_sessions(stop_event: threading.Event, observations: List[Dict[str, Any]]) -> None:
    while not stop_event.is_set():
        timestamp = time.time()
        snapshots = session_snapshot()
        for snapshot in snapshots:
            item = {"timestamp": timestamp, **snapshot}
            observations.append(item)
            log("SESSION_POLL", **item)
        stop_event.wait(0.25)


def winsound_play(path: Path) -> str:
    try:
        import winsound
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_SYNC)
        return "PASS"
    except Exception as exc:
        log("NATIVE_ERROR", path=path, error=repr(exc))
        return "FAIL"


def heard_confirmation(label: str, interactive: bool) -> str:
    if not interactive:
        return "UNKNOWN"
    answer = input(f"{label} HEARD=YES/NO? [y/N] ").strip().lower()
    return "YES" if answer in {"y", "yes"} else "NO"


def play_and_poll(path: Path, interactive: bool) -> Dict[str, Any]:
    observations: List[Dict[str, Any]] = []
    stop_event = threading.Event()
    playback_result: Dict[str, Any] = {"api": "FAIL", "error": "UNKNOWN"}

    def playback() -> None:
        try:
            import winsound
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_SYNC)
            playback_result.update(api="PASS", error="NONE")
        except Exception as exc:
            playback_result.update(api="FAIL", error=repr(exc))

    thread = threading.Thread(target=playback, name="P018NativePlayback", daemon=True)
    poller = threading.Thread(target=poll_sessions, args=(stop_event, observations),
                              name="P018SessionPoller", daemon=True)
    print("10-second 440 Hz tone is playing through Speaker (Realtek(R) Audio).")
    thread.start()
    poller.start()
    thread.join()
    stop_event.set()
    poller.join(timeout=1.0)
    heard = "UNKNOWN"
    if interactive:
        heard = "YES" if input("HEARD=YES/NO? [y/N] ").strip().lower() in {"y", "yes"} else "NO"
    return {"api": playback_result["api"], "error": playback_result["error"],
            "heard": heard, "observations": observations}


def second_native_play(path: Path, interactive: bool) -> Dict[str, str]:
    result = {"api": "NOT_TESTED", "error": "NOT_TESTED", "heard": "UNKNOWN"}
    try:
        winmm = ctypes.windll.winmm
        winmm.PlaySoundW.argtypes = [ctypes.c_wchar_p, wintypes.HMODULE, wintypes.DWORD]
        winmm.PlaySoundW.restype = wintypes.BOOL
        ok = winmm.PlaySoundW(str(path), None, 0x00020000 | 0x00000000)
        result.update(api="PASS" if ok else "FAIL", error="NONE" if ok else "winmm returned FALSE")
        result["heard"] = heard_confirmation("SECOND_NATIVE_TONE", interactive)
    except Exception as exc:
        result.update(api="FAIL", error=repr(exc))
    return result


def peak_activity(observations: List[Dict[str, Any]]) -> str:
    peaks = [item["peak"] for item in observations if isinstance(item.get("peak"), (int, float))]
    if not peaks:
        return "UNKNOWN"
    return "YES" if any(value > 0.001 for value in peaks) else "NO"


def current_process_observations(observations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [item for item in observations
            if item.get("pid") == os.getpid() and not item.get("error")]


def write_report(data: Dict[str, Any]) -> None:
    defaults = data["defaults"]
    console = defaults.get("console", {})
    realtek = data["realtek"]
    session = data["session"]
    lines = ["# P0.18 Audio Session Forensics", "",
             "Generated by `python -m tests.voice_runtime.p018_session_forensics`.", "",
             "API success is not physical-audio proof. Physical results require explicit user confirmation.", "",
             "```text", "P0.18 AUDIO SESSION FORENSICS", "=============================",
             f"WINDOWS_DEFAULT: {console.get('name', 'UNKNOWN')}",
             f"REALTEK_STATE: {realtek.get('state', 'UNKNOWN') if realtek else 'UNKNOWN'}",
             f"MASTER_VOLUME: {data['master_volume']}", f"MASTER_MUTED: {data['master_muted']}",
             f"REALTEK_VOLUME: {data['realtek_volume']}", f"REALTEK_MUTED: {data['realtek_muted']}",
             f"NATIVE_TONE_API: {data['tone_api']}", f"NATIVE_TONE_HEARD: {data['tone_heard']}",
             f"AUDIO_SESSION_FOUND: {session['found']}", f"AUDIO_SESSION_PID: {session['pid']}",
             f"AUDIO_SESSION_ENDPOINT: {session['endpoint']}", f"AUDIO_SESSION_STATE: {session['state']}",
             f"AUDIO_SESSION_VOLUME: {session['volume']}", f"AUDIO_SESSION_MUTED: {session['muted']}",
             f"SESSION_PEAK_ACTIVITY: {data['peak_activity']}",
             f"EXACT_KOKORO_NATIVE: {data['kokoro_heard']}",
             f"SECOND_NATIVE_PATH: {data['second_api']}", f"SECOND_NATIVE_HEARD: {data['second_heard']}",
             "BOUNDARY:", data["boundary"], "```", "", "## Session Polls", "",
             "| Timestamp | PID | Process | State | Volume | Muted | Peak | Endpoint |", "|---:|---:|---|---|---:|---|---:|---|"]
    for item in data["observations"]:
        lines.append(f"| {item.get('timestamp')} | {item.get('pid')} | {item.get('process')} | {item.get('state')} | {item.get('volume')} | {item.get('muted')} | {item.get('peak')} | {item.get('endpoint')} |")
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("REPORT", path=REPORT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--non-interactive", action="store_true", help="leave physical hearing fields UNKNOWN")
    args = parser.parse_args()
    interactive = not args.non_interactive
    audio = enumerate_endpoints()
    defaults = audio.get("defaults", {})
    endpoints = audio.get("endpoints", [])
    realtek = next((item for item in endpoints if "realtek" in item["name"].lower()), None)
    console_props = defaults.get("console", {}).get("properties", {})
    save_tone()
    tone = play_and_poll(TONE_WAV, interactive)
    current = current_process_observations(tone["observations"])
    enumeration_unknown = any(item.get("error") for item in tone["observations"])
    session = {"found": "YES" if current else ("UNKNOWN" if enumeration_unknown or not tone["observations"] else "NO"),
               "pid": os.getpid() if current else "UNKNOWN", "endpoint": "UNKNOWN",
               "state": "UNKNOWN", "volume": "UNKNOWN", "muted": "UNKNOWN"}
    if current:
        latest = current[-1]
        session.update(endpoint=latest.get("endpoint", "UNKNOWN"), state=latest.get("state", "UNKNOWN"),
                       volume=latest.get("volume", "UNKNOWN"), muted=latest.get("muted", "UNKNOWN"))
    second = second_native_play(TONE_WAV, interactive)
    if KOKORO_WAV.exists():
        kokoro_api = winsound_play(KOKORO_WAV)
        kokoro_heard = heard_confirmation("EXACT_KOKORO_NATIVE", interactive) if kokoro_api == "PASS" else "UNKNOWN"
    else:
        kokoro_heard = "UNKNOWN"
    data = {"defaults": defaults, "realtek": realtek, "master_volume": console_props.get("volume", "UNKNOWN"),
            "master_muted": console_props.get("muted", "UNKNOWN"),
            "realtek_volume": realtek["properties"].get("volume", "UNKNOWN") if realtek else "UNKNOWN",
            "realtek_muted": realtek["properties"].get("muted", "UNKNOWN") if realtek else "UNKNOWN",
            "tone_api": tone["api"], "tone_heard": tone["heard"], "kokoro_heard": kokoro_heard,
            "second_api": second["api"], "second_heard": second["heard"], "observations": tone["observations"],
            "session": session, "peak_activity": peak_activity(tone["observations"]),
            "boundary": "NOT_YET_DETERMINED"}
    write_report(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())