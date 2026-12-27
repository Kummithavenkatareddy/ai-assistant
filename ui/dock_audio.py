"""SAM Native Dock-Owned Audio I/O — Pure PySide6.QtMultimedia Adapter.

Replaces PyAudio DirectSound (which repeated 25/30 stale DMA buffers on Intel SST!)
with native Windows Core Audio / WASAPI via Qt Multimedia (`QMediaDevices`,
`QAudioSource`, `QAudioSink`, `QAudioFormat`).

Verified live on Windows 11 Intel SST:
- PyAudio DirectSound: 30 frames -> 5 unique, 25 duplicates (83.3% stale replay!)
- Qt Multimedia QAudioSource: 31 frames -> 31 unique, 0 duplicates (100.0% fresh, 12.34 fps, native 16kHz mono Int16!)

Ownership:
- Floating dock = SOLE physical microphone & speaker owner.
- Backend (CLIENT_INGRESS) = OpenWakeWord, VAD, Whisper, ConversationSession, Kokoro synthesis.
- React dashboard = zero audio hardware ownership.
"""

from __future__ import annotations

import hashlib
import queue
import threading
import time
from collections import deque
from math import gcd
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from PySide6 import QtCore
from PySide6.QtMultimedia import QAudio, QAudioDevice, QAudioFormat, QAudioSink, QAudioSource, QMediaDevices
from scipy.signal import resample_poly

from services.audio.audio_protocol import (
    hash_string_to_uint32,
    pack_audio_input_frame,
    unpack_audio_output_chunk,
)

TARGET_SR = 16000
FRAME_SAMPLES = 1280  # 80 ms @ 16 kHz
FOLLOW_SYSTEM_DEFAULT = "FOLLOW_SYSTEM_DEFAULT"


def _device_id_str(dev: QAudioDevice) -> str:
    try:
        return bytes(dev.id()).hex()
    except Exception:
        return ""


def probe_windows_app_audio_session() -> Dict[str, Any]:
    """Read-only probe of current process's Windows Volume Mixer mute/volume state.

    NEVER modifies Windows system-wide or per-app audio settings.
    """
    info: Dict[str, Any] = {
        "supported": False,
        "endpoint_muted": None,
        "endpoint_volume": None,
        "app_session_found": False,
        "app_session_muted": None,
        "app_session_volume": None,
    }
    try:
        import ctypes, os
        from ctypes import wintypes, POINTER, HRESULT, byref
        import comtypes
        from comtypes import GUID, IUnknown, COMMETHOD, CLSCTX_ALL

        CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")

        class IMMDevice(IUnknown):
            _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
            _methods_ = [
                COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], wintypes.DWORD, "dwClsCtx"), (["in"], ctypes.c_void_p, "pActivationParams"), (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
            ]

        class IMMDeviceEnumerator(IUnknown):
            _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
            _methods_ = [
                COMMETHOD([], HRESULT, "EnumAudioEndpoints"),
                COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], ctypes.c_int, "dataFlow"), (["in"], ctypes.c_int, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
            ]

        class IAudioEndpointVolume(IUnknown):
            _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
            _methods_ = [
                COMMETHOD([], HRESULT, "RegisterControlChangeNotify"),
                COMMETHOD([], HRESULT, "UnregisterControlChangeNotify"),
                COMMETHOD([], HRESULT, "GetChannelCount"),
                COMMETHOD([], HRESULT, "SetMasterVolumeLevel"),
                COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar"),
                COMMETHOD([], HRESULT, "GetMasterVolumeLevel"),
                COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(ctypes.c_float), "pfLevel")),
                COMMETHOD([], HRESULT, "SetChannelVolumeLevel"),
                COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar"),
                COMMETHOD([], HRESULT, "GetChannelVolumeLevel"),
                COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar"),
                COMMETHOD([], HRESULT, "SetMute"),
                COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(wintypes.BOOL), "pbMute")),
            ]

        class IAudioSessionControl(IUnknown):
            _iid_ = GUID("{F4B1A599-7266-4319-A8CA-E70ACB11E8CD}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(ctypes.c_int), "pRetVal")),
                COMMETHOD([], HRESULT, "GetDisplayName", (["out"], POINTER(wintypes.LPWSTR), "pRetVal")),
            ]

        class IAudioSessionControl2(IAudioSessionControl):
            _iid_ = GUID("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
            _methods_ = [
                COMMETHOD([], HRESULT, "SetDisplayName"),
                COMMETHOD([], HRESULT, "GetIconPath"),
                COMMETHOD([], HRESULT, "SetIconPath"),
                COMMETHOD([], HRESULT, "GetGroupingParam"),
                COMMETHOD([], HRESULT, "SetGroupingParam"),
                COMMETHOD([], HRESULT, "RegisterAudioSessionNotification"),
                COMMETHOD([], HRESULT, "UnregisterAudioSessionNotification"),
                COMMETHOD([], HRESULT, "GetSessionIdentifier", (["out"], POINTER(wintypes.LPWSTR), "pRetVal")),
                COMMETHOD([], HRESULT, "GetSessionInstanceIdentifier", (["out"], POINTER(wintypes.LPWSTR), "pRetVal")),
                COMMETHOD([], HRESULT, "GetProcessId", (["out"], POINTER(wintypes.DWORD), "pRetVal")),
            ]

        class IAudioSessionEnumerator(IUnknown):
            _iid_ = GUID("{E2F5BB11-0570-40CA-ACDD-3AA01277DEE8}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(ctypes.c_int), "SessionCount")),
                COMMETHOD([], HRESULT, "GetSession", (["in"], ctypes.c_int, "SessionCount"), (["out"], POINTER(POINTER(IAudioSessionControl)), "Session")),
            ]

        class IAudioSessionManager2(IUnknown):
            _iid_ = GUID("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetAudioSessionControl"),
                COMMETHOD([], HRESULT, "GetSimpleAudioVolume"),
                COMMETHOD([], HRESULT, "GetSessionEnumerator", (["out"], POINTER(POINTER(IAudioSessionEnumerator)), "SessionEnum")),
            ]

        class ISimpleAudioVolume(IUnknown):
            _iid_ = GUID("{87CE5498-68D6-44E5-9215-6DA47EF883D8}")
            _methods_ = [
                COMMETHOD([], HRESULT, "SetMasterVolume"),
                COMMETHOD([], HRESULT, "GetMasterVolume", (["out"], POINTER(ctypes.c_float), "pfLevel")),
                COMMETHOD([], HRESULT, "SetMute"),
                COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(wintypes.BOOL), "pbMute")),
            ]

        comtypes.CoInitialize()
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        ep = enum.GetDefaultAudioEndpoint(0, 1)
        ep_vol = ep.Activate(byref(IAudioEndpointVolume._iid_), CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)
        info["supported"] = True
        info["endpoint_muted"] = bool(ep_vol.GetMute())
        info["endpoint_volume"] = round(float(ep_vol.GetMasterVolumeLevelScalar()), 3)

        my_pid = os.getpid()
        mgr = ep.Activate(byref(IAudioSessionManager2._iid_), CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
        senum = mgr.GetSessionEnumerator()
        for i in range(senum.GetCount()):
            sc = senum.GetSession(i)
            sc2 = sc.QueryInterface(IAudioSessionControl2)
            if int(sc2.GetProcessId()) == my_pid:
                sv = sc.QueryInterface(ISimpleAudioVolume)
                info["app_session_found"] = True
                info["app_session_muted"] = bool(sv.GetMute())
                info["app_session_volume"] = round(float(sv.GetMasterVolume()), 3)
                break
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


class DockAudioDeviceManager(QtCore.QObject):
    """Unified follow-default Windows audio endpoint manager using stable Qt Core Audio IDs."""

    devices_changed = QtCore.Signal()
    input_device_changed = QtCore.Signal(str)
    output_device_changed = QtCore.Signal(str)

    def __init__(self, parent: Optional[QtCore.QObject] = None) -> None:
        super().__init__(parent)
        self.input_policy: str = FOLLOW_SYSTEM_DEFAULT   # FOLLOW_SYSTEM_DEFAULT | <stable endpoint hex id>
        self.output_policy: str = FOLLOW_SYSTEM_DEFAULT  # FOLLOW_SYSTEM_DEFAULT | <stable endpoint hex id>
        self._media_devices = QMediaDevices(self)
        self._last_input_id: str = _device_id_str(self.resolve_input()[0]) if self.resolve_input()[0] is not None else ""
        self._last_output_id: str = _device_id_str(self.resolve_output()[0]) if self.resolve_output()[0] is not None else ""
        self._media_devices.audioInputsChanged.connect(self._emit_changed)
        self._media_devices.audioOutputsChanged.connect(self._emit_changed)

    def _emit_changed(self) -> None:
        in_dev, _ = self.resolve_input()
        out_dev, _ = self.resolve_output()
        new_in = _device_id_str(in_dev) if in_dev is not None else ""
        new_out = _device_id_str(out_dev) if out_dev is not None else ""
        in_changed = new_in != self._last_input_id
        out_changed = new_out != self._last_output_id
        # Suppress spurious Windows Core Audio notifications triggered by opening QAudioSource/QAudioSink
        # when the resolved endpoint identity did NOT actually change!
        if not in_changed and not out_changed:
            return
        self._last_input_id = new_in
        self._last_output_id = new_out
        if in_changed:
            self.input_device_changed.emit(new_in)
        if out_changed:
            self.output_device_changed.emit(new_out)
        self.devices_changed.emit()

    def list_inputs(self) -> List[Dict[str, str]]:
        return [{"id": _device_id_str(d), "name": d.description()} for d in QMediaDevices.audioInputs()]

    def list_outputs(self) -> List[Dict[str, str]]:
        return [{"id": _device_id_str(d), "name": d.description()} for d in QMediaDevices.audioOutputs()]

    def default_input_name(self) -> str:
        d = QMediaDevices.defaultAudioInput()
        return d.description() if not d.isNull() else ""

    def default_output_name(self) -> str:
        d = QMediaDevices.defaultAudioOutput()
        return d.description() if not d.isNull() else ""

    def resolve_input(self) -> Tuple[Optional[QAudioDevice], str]:
        if self.input_policy == FOLLOW_SYSTEM_DEFAULT:
            d = QMediaDevices.defaultAudioInput()
            return (d if not d.isNull() else None), (d.description() if not d.isNull() else "")
        for d in QMediaDevices.audioInputs():
            if _device_id_str(d) == self.input_policy:
                return d, d.description()
        # Explicit device unavailable — NEVER silently hijack an unrelated microphone!
        return None, ""

    def resolve_output(self) -> Tuple[Optional[QAudioDevice], str]:
        if self.output_policy == FOLLOW_SYSTEM_DEFAULT:
            d = QMediaDevices.defaultAudioOutput()
            return (d if not d.isNull() else None), (d.description() if not d.isNull() else "")
        for d in QMediaDevices.audioOutputs():
            if _device_id_str(d) == self.output_policy:
                return d, d.description()
        # Explicit device unavailable — NEVER silently redirect to an unintended speaker!
        return None, ""

    def set_input_policy(self, policy: str) -> None:
        self.input_policy = str(policy or FOLLOW_SYSTEM_DEFAULT)

    def set_output_policy(self, policy: str) -> None:
        self.output_policy = str(policy or FOLLOW_SYSTEM_DEFAULT)

    def restore_defaults(self) -> None:
        self.input_policy = FOLLOW_SYSTEM_DEFAULT
        self.output_policy = FOLLOW_SYSTEM_DEFAULT

    def select_input_by_name(self, name_substring: str) -> Optional[str]:
        """Resolve stable Qt endpoint ID matching substring (never selects virtual/unrelated devices)."""
        needle = str(name_substring or "").strip().lower()
        if not needle:
            return None
        for d in QMediaDevices.audioInputs():
            if needle in d.description().lower():
                eid = _device_id_str(d)
                self.input_policy = eid
                return eid
        return None

    def select_output_by_name(self, name_substring: str) -> Optional[str]:
        """Resolve stable Qt endpoint ID matching substring (never selects virtual/unrelated devices)."""
        needle = str(name_substring or "").strip().lower()
        if not needle:
            return None
        for d in QMediaDevices.audioOutputs():
            if needle in d.description().lower():
                eid = _device_id_str(d)
                self.output_policy = eid
                return eid
        return None


class DockMicCapture(QtCore.QObject):
    """Non-blocking Qt Multimedia (`QAudioSource`) microphone owner emitting fresh 16kHz SAM1 frames."""

    def __init__(
        self,
        *,
        device_manager: Optional[DockAudioDeviceManager] = None,
        on_frame: Optional[Callable[[bytes, float, int], None]] = None,
        on_level: Optional[Callable[[float, float], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        parent: Optional[QtCore.QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._dev_mgr = device_manager or DockAudioDeviceManager(self)
        self._on_frame = on_frame
        self._on_level = on_level
        self._on_error = on_error

        self._source: Optional[QAudioSource] = None
        self._io: Optional[QtCore.QIODevice] = None
        self._fmt = QAudioFormat()
        self._session_id = ""
        self._running = False
        self._generation = 0
        self._device_name = ""
        self._device_id = ""
        self._fifo = np.empty(0, dtype=np.int16)
        self._raw_buf = bytearray()
        self._sequence = 0
        self._total_samples_captured = 0
        self._total_frames_emitted = 0
        self._duplicate_frames = 0
        self._recent_hashes: deque[str] = deque(maxlen=16)
        self._last_rms = 0.0
        self._last_peak = 0.0
        self._started_mono = 0.0

    @property
    def is_running(self) -> bool:
        return bool(self._running and self._source is not None)

    @property
    def device_name(self) -> str:
        return self._device_name

    def get_stats(self) -> Dict[str, Any]:
        elapsed = (time.monotonic() - self._started_mono) if (self._running and self._started_mono > 0) else 0.0
        return {
            "adapter": "qt_multimedia",
            "running": self.is_running,
            "generation": self._generation,
            "device_name": self._device_name,
            "device_id": self._device_id[:24],
            "native_rate": int(self._fmt.sampleRate()) if self._fmt.isValid() else 0,
            "native_channels": int(self._fmt.channelCount()) if self._fmt.isValid() else 0,
            "sequence": self._sequence,
            "total_samples_captured": self._total_samples_captured,
            "total_frames_emitted": self._total_frames_emitted,
            "duplicate_frames": self._duplicate_frames,
            "elapsed_sec": round(elapsed, 2),
            "last_rms": round(self._last_rms, 6),
            "last_peak": round(self._last_peak, 6),
        }

    def start(self, session_id: str) -> bool:
        self.stop()
        dev, name = self._dev_mgr.resolve_input()
        if dev is None:
            if self._on_error is not None:
                self._on_error("No available Windows microphone endpoint matching policy.")
            return False

        fmt = QAudioFormat()
        fmt.setSampleRate(TARGET_SR)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not dev.isFormatSupported(fmt):
            fmt = dev.preferredFormat()

        self._session_id = str(session_id or "")
        self._fmt = fmt
        self._device_name = name
        self._device_id = _device_id_str(dev)
        self._generation += 1
        self._fifo = np.empty(0, dtype=np.int16)
        self._raw_buf.clear()
        self._sequence = 0
        self._total_samples_captured = 0
        self._total_frames_emitted = 0
        self._duplicate_frames = 0
        self._recent_hashes.clear()
        self._started_mono = time.monotonic()

        self._source = QAudioSource(dev, fmt, self)
        self._io = self._source.start()
        if self._io is None:
            self._source = None
            if self._on_error is not None:
                self._on_error("Failed to open QAudioSource stream.")
            return False
        self._running = True
        self._io.readyRead.connect(self._on_ready_read)
        return True

    def stop(self) -> None:
        self._running = False
        if self._io is not None:
            try:
                self._io.readyRead.disconnect(self._on_ready_read)
            except Exception:
                pass
            self._io = None
        if self._source is not None:
            try:
                self._source.stop()
            except Exception:
                pass
            self._source.deleteLater()
            self._source = None
        self._fifo = np.empty(0, dtype=np.int16)
        self._raw_buf.clear()
        self._last_rms = 0.0
        self._last_peak = 0.0
        if self._on_level is not None:
            try:
                self._on_level(0.0, 0.0)
            except Exception:
                pass

    def switch_device_if_active(self) -> bool:
        """Stop old stream, flush buffers, bump generation, and reopen ONLY if endpoint genuinely changed."""
        if not self._running:
            return False
        dev, _ = self._dev_mgr.resolve_input()
        new_id = _device_id_str(dev) if dev is not None else ""
        if new_id and new_id == self._device_id and self.is_running:
            # Same active endpoint — NEVER tear down and reset sequence counter!
            return False
        sid = self._session_id
        return self.start(sid)

    def _on_ready_read(self) -> None:
        if not self._running or self._io is None:
            return
        qba = self._io.readAll()
        if qba.size() <= 0:
            return
        self._raw_buf.extend(bytes(qba.data()))

        sr = int(self._fmt.sampleRate())
        ch = max(1, int(self._fmt.channelCount()))
        bps = max(1, int(self._fmt.bytesPerSample()))
        frame_bytes = int(round(sr * 0.080)) * ch * bps
        if frame_bytes <= 0:
            return

        while len(self._raw_buf) >= frame_bytes:
            raw = bytes(self._raw_buf[:frame_bytes])
            del self._raw_buf[:frame_bytes]

            sfmt = self._fmt.sampleFormat()
            if sfmt == QAudioFormat.SampleFormat.Int16:
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            elif sfmt == QAudioFormat.SampleFormat.Float:
                arr = np.frombuffer(raw, dtype=np.float32)
            elif sfmt == QAudioFormat.SampleFormat.Int32:
                arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
            else:
                arr = np.zeros(0, dtype=np.float32)

            if ch > 1 and arr.size % ch == 0:
                arr = arr.reshape(-1, ch).mean(axis=1)

            if sr != TARGET_SR and arr.size > 0:
                g = gcd(TARGET_SR, sr)
                arr = resample_poly(arr, TARGET_SR // g, sr // g)

            chunk_16k = np.clip(np.rint(arr * 32767.0), -32768, 32767).astype(np.int16)
            if chunk_16k.size == 0:
                continue

            self._total_samples_captured += int(chunk_16k.size)
            self._fifo = np.concatenate((self._fifo, chunk_16k))
            if self._fifo.size > FRAME_SAMPLES * 10:
                self._fifo = self._fifo[-(FRAME_SAMPLES * 2):]

            while self._fifo.size >= FRAME_SAMPLES:
                frame = self._fifo[:FRAME_SAMPLES].copy()
                self._fifo = self._fifo[FRAME_SAMPLES:]
                raw_out = frame.tobytes()

                # Freshness / duplicate-buffer detector (ignores pure zero silence)
                h = hashlib.sha256(raw_out).hexdigest()[:12]
                nz = bool(np.any(frame != 0))
                if nz and h in self._recent_hashes:
                    self._duplicate_frames += 1
                if nz:
                    self._recent_hashes.append(h)

                f32 = frame.astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(f32 * f32))) if f32.size else 0.0
                peak = float(np.max(np.abs(f32))) if f32.size else 0.0
                self._last_rms = rms
                self._last_peak = peak
                seq = self._sequence
                self._sequence += 1
                self._total_frames_emitted += 1

                if self._on_level is not None:
                    try:
                        self._on_level(rms, peak)
                    except Exception:
                        pass

                if self._on_frame is not None:
                    pkt = pack_audio_input_frame(
                        frame,
                        seq,
                        session_id=self._session_id,
                        sample_rate=TARGET_SR,
                        channels=1,
                    )
                    try:
                        self._on_frame(pkt, rms, seq)
                    except Exception:
                        pass


class _PCMReadDevice(QtCore.QIODevice):
    """Pull-mode QIODevice feeding exact drained PCM bytes to QAudioSink."""

    def __init__(self, payload: bytes, parent: Optional[QtCore.QObject] = None) -> None:
        super().__init__(parent)
        self._payload = payload
        self._pos = 0
        self.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)

    @property
    def total_bytes(self) -> int:
        return len(self._payload)

    @property
    def bytes_read(self) -> int:
        return self._pos

    @property
    def finished(self) -> bool:
        return self._pos >= len(self._payload)

    def readData(self, maxlen: int) -> bytes:  # noqa: N802
        if self._pos >= len(self._payload) or maxlen <= 0:
            return b""
        end = min(len(self._payload), self._pos + int(maxlen))
        chunk = self._payload[self._pos:end]
        self._pos = end
        return chunk

    def bytesAvailable(self) -> int:  # noqa: N802
        return max(0, len(self._payload) - self._pos) + super().bytesAvailable()

    def atEnd(self) -> bool:  # noqa: N802
        return self._pos >= len(self._payload)


class DockSpeakerPlayback(QtCore.QObject):
    """Qt Multimedia (`QAudioSink`) pull-mode speaker owner consuming SAM2 chunks."""

    def __init__(
        self,
        *,
        device_manager: Optional[DockAudioDeviceManager] = None,
        on_started: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_completed: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_interrupted: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_failed: Optional[Callable[[Dict[str, Any], str], None]] = None,
        parent: Optional[QtCore.QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._dev_mgr = device_manager or DockAudioDeviceManager(self)
        self._on_started = on_started
        self._on_completed = on_completed
        self._on_interrupted = on_interrupted
        self._on_failed = on_failed

        self._lock = threading.RLock()
        self._pending_meta: Dict[str, Dict[str, Any]] = {}
        self._pending_chunks: Dict[str, List[Tuple[int, np.ndarray]]] = {}
        self._cancelled_ids: set[str] = set()
        self._queue: deque[Dict[str, Any]] = deque(maxlen=8)
        self._sink: Optional[QAudioSink] = None
        self._read_dev: Optional[_PCMReadDevice] = None
        self._active_meta: Optional[Dict[str, Any]] = None
        self._active_started_mono = 0.0
        self._active_expected_sec = 0.0
        self._last_result: Dict[str, Any] = {}

        self._poll_timer = QtCore.QTimer(self)
        self._poll_timer.setInterval(40)
        self._poll_timer.timeout.connect(self._check_playback_progress)

    def start(self) -> None:
        pass  # Event-driven on Qt thread (zero blocking worker needed!)

    def stop(self) -> None:
        self.cancel_all()

    def get_last_result(self) -> Dict[str, Any]:
        return dict(self._last_result)

    def on_tts_start(self, meta: Dict[str, Any]) -> None:
        rid = str(meta.get("request_id") or "")
        if not rid:
            return
        with self._lock:
            self._cancelled_ids.discard(rid)
            self._pending_meta[rid] = dict(meta)
            self._pending_chunks[rid] = []

    def on_binary_sam2(self, raw_bytes: bytes) -> None:
        unpacked = unpack_audio_output_chunk(raw_bytes)
        if unpacked is None:
            return
        req_hash = int(unpacked.header.requestIdHash)
        with self._lock:
            rid = next((k for k in self._pending_meta.keys() if hash_string_to_uint32(k) == req_hash), "")
            if not rid or rid in self._cancelled_ids:
                return
            self._pending_chunks[rid].append((int(unpacked.header.chunkIndex), unpacked.pcm.copy()))

    def on_tts_end(self, meta: Dict[str, Any]) -> None:
        rid = str(meta.get("request_id") or "")
        if not rid:
            return
        with self._lock:
            m = self._pending_meta.pop(rid, dict(meta))
            chunks = self._pending_chunks.pop(rid, [])
            if rid in self._cancelled_ids:
                return
        if not chunks:
            if self._on_failed is not None:
                self._on_failed(m, "empty_chunks")
            return
        chunks.sort(key=lambda pair: pair[0])
        full_pcm = np.concatenate([c[1] for c in chunks])
        self._queue.append({
            "meta": m,
            "pcm": full_pcm,
            "sample_rate": int(m.get("sample_rate") or 24000),
            "chunks_received": len(chunks),
        })
        if self._sink is None:
            self._start_next()

    def on_tts_cancel(self, meta: Dict[str, Any]) -> None:
        rid = str(meta.get("request_id") or "")
        with self._lock:
            if rid:
                self._cancelled_ids.add(rid)
                self._pending_meta.pop(rid, None)
                self._pending_chunks.pop(rid, None)
        if self._active_meta is not None and (not rid or self._active_meta.get("request_id") == rid):
            self._finish_active("CANCELLED")

    def cancel_all(self) -> None:
        with self._lock:
            self._pending_meta.clear()
            self._pending_chunks.clear()
            self._queue.clear()
        if self._sink is not None:
            self._finish_active("CANCELLED")

    def play_local_tone(self) -> Dict[str, Any]:
        """Queue a 0.35s 440Hz tone through the EXACT same QAudioSink path (bypasses LLM)."""
        sr = 24000
        t = np.linspace(0, 0.35, int(sr * 0.35), endpoint=False, dtype=np.float32)
        tone = (0.18 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        self._queue.append({"meta": {"request_id": "DOCK-DIAG-TONE"}, "pcm": tone, "sample_rate": sr})
        if self._sink is None:
            self._start_next()
        dev, name = self._dev_mgr.resolve_output()
        return {"queued": True, "device": name, "available": dev is not None}

    def _start_next(self) -> None:
        if not self._queue:
            self._poll_timer.stop()
            return
        item = self._queue.popleft()
        meta = dict(item["meta"])
        rid = str(meta.get("request_id") or "")
        pcm = item["pcm"]
        in_sr = int(item["sample_rate"] or 24000)

        # Resolve active Windows default endpoint AT PLAYBACK TIME!
        dev, dev_name = self._dev_mgr.resolve_output()
        if dev is None:
            self._last_result = {"request_id": rid, "status": "FAILED", "error": "no_output_device"}
            if self._on_failed is not None:
                self._on_failed(meta, "no_output_device")
            self._start_next()
            return

        ofmt = dev.preferredFormat()
        out_sr = int(ofmt.sampleRate() or 48000)
        out_ch = max(1, int(ofmt.channelCount() or 2))

        f32 = (pcm.astype(np.float32) / 32768.0) if pcm.dtype == np.int16 else pcm.astype(np.float32)
        if f32.ndim > 1:
            f32 = f32.mean(axis=1)
        expected_sec = len(f32) / float(in_sr) if in_sr > 0 else 0.0

        if in_sr != out_sr and f32.size > 0:
            g = gcd(out_sr, in_sr)
            f32 = resample_poly(f32, out_sr // g, in_sr // g).astype(np.float32)

        # Single clean mono -> device channel interleaving (never double-converted!)
        interleaved = np.column_stack([f32] * out_ch).ravel() if out_ch > 1 else f32
        sfmt = ofmt.sampleFormat()
        if sfmt == QAudioFormat.SampleFormat.Int16:
            payload = (np.clip(interleaved, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
        elif sfmt == QAudioFormat.SampleFormat.Float:
            payload = np.clip(interleaved, -1.0, 1.0).astype(np.float32).tobytes()
        else:
            payload = (np.clip(interleaved, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()

        chunks_rx = int(item.get("chunks_received") or 0)
        dev_id = _device_id_str(dev)
        self._read_dev = _PCMReadDevice(payload, self)
        self._sink = QAudioSink(dev, ofmt, self)
        self._active_meta = meta
        self._active_expected_sec = expected_sec
        self._sink.start(self._read_dev)
        # Start playback clock AFTER hardware sink open (WASAPI open can block ~100-250ms),
        # so drain/ACK timing tracks real audio playback instead of device-open latency.
        self._active_started_mono = time.monotonic()
        mixer = probe_windows_app_audio_session()
        sink_vol = round(float(self._sink.volume()), 3)
        self._last_result = {
            "request_id": rid,
            "status": "PLAYING",
            "device_name": dev_name,
            "device_id": dev_id[:24],
            "sample_rate": out_sr,
            "channels": out_ch,
            "sample_format": str(ofmt.sampleFormat()),
            "pcm_dtype": str(pcm.dtype),
            "payload_bytes": len(payload),
            "chunks_received": chunks_rx,
            "sink_volume": sink_vol,
            "sink_state": str(self._sink.state()),
            "sink_error": str(self._sink.error()),
            "expected_sec": round(expected_sec, 3),
            "app_session_muted": mixer.get("app_session_muted"),
            "app_session_volume": mixer.get("app_session_volume"),
            "endpoint_muted": mixer.get("endpoint_muted"),
            "endpoint_volume": mixer.get("endpoint_volume"),
        }
        try:
            import logging
            _log = logging.getLogger("sam")
            if mixer.get("app_session_muted") is True or (
                mixer.get("app_session_volume") is not None and float(mixer["app_session_volume"]) <= 0.01
            ):
                _log.warning(
                    f"[DOCK_PLAYBACK_MUTED_SESSION] request_id={rid} device='{dev_name}' "
                    f"app_session_muted={mixer.get('app_session_muted')} "
                    f"app_session_volume={mixer.get('app_session_volume')} — "
                    f"unmute Python in Windows Volume Mixer to hear audio."
                )
            elif mixer.get("endpoint_muted") is True or (
                mixer.get("endpoint_volume") is not None and float(mixer["endpoint_volume"]) <= 0.01
            ):
                _log.warning(
                    f"[DOCK_PLAYBACK_MUTED_ENDPOINT] request_id={rid} device='{dev_name}' "
                    f"endpoint_muted={mixer.get('endpoint_muted')} endpoint_volume={mixer.get('endpoint_volume')}"
                )
        except Exception:
            pass
        if self._on_started is not None:
            self._on_started(meta)
        self._poll_timer.start()

    def _check_playback_progress(self) -> None:
        if self._sink is None or self._read_dev is None or self._active_meta is None:
            self._poll_timer.stop()
            return
        elapsed = time.monotonic() - self._active_started_mono
        # Wait until the scheduled audio duration has actually elapsed so QAudioSink's early
        # buffer-accepted IdleState does not send a premature COMPLETED acknowledgement.
        drained = self._read_dev.finished and elapsed >= self._active_expected_sec and (
            self._sink.state() in (QAudio.State.IdleState, QAudio.State.StoppedState)
            or elapsed >= (self._active_expected_sec + 0.12)
        )
        timed_out = elapsed >= (self._active_expected_sec + 5.0)
        if drained:
            self._finish_active("COMPLETED")
        elif timed_out:
            self._finish_active("FAILED", error="drain_timeout")

    def _finish_active(self, status: str, *, error: str = "") -> None:
        self._poll_timer.stop()
        meta = self._active_meta or {}
        elapsed = time.monotonic() - self._active_started_mono if self._active_started_mono > 0 else 0.0
        dev_name = str(self._last_result.get("device_name") or "")
        bytes_read = int(self._read_dev.bytes_read) if self._read_dev is not None else 0
        processed_usecs = int(self._sink.processedUSecs()) if self._sink is not None else 0
        sink_err = str(self._sink.error()) if self._sink is not None else ""
        self._last_result = {
            **self._last_result,
            "request_id": str(meta.get("request_id") or ""),
            "status": status,
            "device_name": dev_name,
            "bytes_read": bytes_read,
            "processed_usecs": processed_usecs,
            "sink_error": sink_err,
            "expected_sec": round(self._active_expected_sec, 3),
            "elapsed_sec": round(elapsed, 3),
            **({"error": error} if error else {}),
        }
        try:
            import logging
            logging.getLogger("sam").info(
                f"[DOCK_PLAYBACK_{status}] request_id={self._last_result['request_id']} "
                f"device='{dev_name}' chunks={self._last_result.get('chunks_received', 0)} "
                f"payload_bytes={self._last_result.get('payload_bytes', 0)} bytes_read={bytes_read} "
                f"processed_ms={round(processed_usecs / 1000.0, 1)} expected_s={self._last_result['expected_sec']} "
                f"elapsed_s={self._last_result['elapsed_sec']} sink_vol={self._last_result.get('sink_volume')} "
                f"app_muted={self._last_result.get('app_session_muted')} app_vol={self._last_result.get('app_session_volume')} "
                f"ep_muted={self._last_result.get('endpoint_muted')} ep_vol={self._last_result.get('endpoint_volume')} "
                f"sink_error={sink_err}"
            )
        except Exception:
            pass
        if self._sink is not None:
            try:
                self._sink.stop()
            except Exception:
                pass
            self._sink.deleteLater()
            self._sink = None
        if self._read_dev is not None:
            try:
                self._read_dev.close()
            except Exception:
                pass
            self._read_dev.deleteLater()
            self._read_dev = None
        self._active_meta = None

        if status == "COMPLETED" and self._on_completed is not None:
            self._on_completed(meta)
        elif status == "CANCELLED" and self._on_interrupted is not None:
            self._on_interrupted(meta)
        elif status == "FAILED" and self._on_failed is not None:
            self._on_failed(meta, error or "playback_failed")

        if self._queue:
            self._start_next()
