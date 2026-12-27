"""
Audio Ingress Gateway for SAM Desktop Server.

Responsibilities:
- Ingests authenticated binary SAM1 audio frames from connected clients.
- Validates protocol magic, version, format (16kHz mono PCM16, 1280 samples), and frame size.
- Tracks per-client audio session state, sequence ordering, and dropped frame metrics.
- Converts PCM16 Little-Endian to normalized 16kHz mono Float32 numpy arrays.
- Feeds AudioInputRuntime consumers (OpenWakeWord, TurnManager VAD, STT).
- Never opens or touches physical PyAudio hardware.
"""

from __future__ import annotations

import struct
import time
import threading
from typing import Optional, Dict, Any, Tuple
import numpy as np

from logs.logger import logger
from services.audio.audio_input_runtime import get_audio_input_runtime

# Protocol Constants
SAM1_MAGIC = 0x53414D31  # "SAM1" (Big-Endian uint32)
SAM1_HEADER_SIZE = 32
EXPECTED_SAMPLE_RATE = 16000
EXPECTED_CHANNELS = 1
EXPECTED_SAMPLES_PER_FRAME = 1280  # 80ms @ 16kHz
EXPECTED_PAYLOAD_BYTES = EXPECTED_SAMPLES_PER_FRAME * 2  # 2560 bytes (int16)
EXPECTED_TOTAL_FRAME_BYTES = SAM1_HEADER_SIZE + EXPECTED_PAYLOAD_BYTES  # 2592 bytes
MAX_FRAME_SIZE_LIMIT = 10240  # 10KB hard safety limit


class IngressSessionState:
    """Tracks state and telemetry for a single client audio ingress session."""

    def __init__(self, session_id: str, client_id: str):
        self.session_id = session_id
        self.client_id = client_id
        self.created_at = time.time()
        self.last_frame_at = 0.0
        self.last_frame_mono = 0.0
        self.last_interval_ms = 0.0
        self.frames_received = 0
        self.frames_dropped = 0
        self.last_sequence = -1
        self.sequence_restarts = 0
        self.total_samples_received = 0
        self.is_active = True
        self.is_muted = False
        self.mute_pause_pending = False
        self.lock = threading.Lock()

    def set_muted(self, muted: bool) -> None:
        with self.lock:
            muted_bool = bool(muted)
            if muted_bool and not self.is_muted:
                self.is_muted = True
                self.mute_pause_pending = True
            elif not muted_bool and self.is_muted:
                self.is_muted = False
                self.mute_pause_pending = True

    def record_frame(self, sequence: int) -> Tuple[bool, int, bool]:
        with self.lock:
            now = time.time()
            now_mono = time.monotonic()
            gap = 0
            resumed_from_mute = False
            # Handle clean WS reconnect sequence restart without inflating dropped frame counts
            if sequence == 0 and self.last_sequence > 0:
                self.last_sequence = -1
                self.sequence_restarts += 1
            if self.mute_pause_pending:
                # Intentional client-side mute suspension resets sequence continuity cleanly
                self.mute_pause_pending = False
                self.is_muted = False
                resumed_from_mute = True
            elif self.last_sequence != -1 and sequence > self.last_sequence + 1:
                gap = sequence - (self.last_sequence + 1)
                self.frames_dropped += gap
            self.last_interval_ms = (now_mono - self.last_frame_mono) * 1000.0 if self.last_frame_mono > 0 else 0.0
            self.last_frame_mono = now_mono
            self.last_sequence = sequence
            self.frames_received += 1
            self.last_frame_at = now
            return True, gap, resumed_from_mute


class AudioIngressGateway:
    """
    Singleton Audio Ingress Gateway mediating client audio transport to voice intelligence.
    """

    def __init__(self):
        self._sessions: Dict[str, IngressSessionState] = {}
        self._lock = threading.RLock()
        self._audio_input_runtime = None
        self._last_signal_log_mono = 0.0
        self._last_signal_snapshot: Dict[str, Any] = {}

    def _get_air(self):
        if self._audio_input_runtime is None:
            self._audio_input_runtime = get_audio_input_runtime()
        return self._audio_input_runtime

    def start_session(self, session_id: str, client_id: str = "default") -> IngressSessionState:
        """Initializes or registers an authenticated client audio session."""
        with self._lock:
            state = IngressSessionState(session_id=session_id, client_id=client_id)
            self._sessions[session_id] = state
            logger.info(f"[AUDIO_INGRESS] Audio session started: id={session_id} client={client_id}")
            # Ensure AudioInputRuntime is running in client ingress mode
            air = self._get_air()
            if not air.is_running:
                air.start()
            return state

    def set_muted(self, session_id: Optional[str], muted: bool) -> None:
        """Marks an ingress session as intentionally muted or unmuted so resume never counts as dropped frames."""
        with self._lock:
            if session_id and session_id in self._sessions:
                self._sessions[session_id].set_muted(muted)
                return
            for st in self._sessions.values():
                if st.is_active:
                    st.set_muted(muted)

    def stop_session(self, session_id: str) -> None:
        """Releases client audio session resources."""
        with self._lock:
            session = self._sessions.pop(session_id, None)
            if session:
                session.is_active = False
                logger.info(
                    f"[AUDIO_INGRESS] Audio session stopped: id={session_id} "
                    f"frames_received={session.frames_received} frames_dropped={session.frames_dropped}"
                )

    def get_session(self, session_id: str) -> Optional[IngressSessionState]:
        with self._lock:
            return self._sessions.get(session_id)

    def process_binary_frame(
        self,
        raw_bytes: bytes,
        session_id: Optional[str] = None
    ) -> Tuple[bool, Optional[str]]:
        """
        Validates, decodes, and distributes a binary SAM1 audio input frame.
        Returns: (success: bool, error_message: Optional[str])
        """
        byte_len = len(raw_bytes)
        if byte_len < SAM1_HEADER_SIZE:
            return False, f"Frame too short ({byte_len} bytes < {SAM1_HEADER_SIZE})"

        if byte_len > MAX_FRAME_SIZE_LIMIT:
            return False, f"Frame exceeds maximum safety size ({byte_len} > {MAX_FRAME_SIZE_LIMIT})"

        # Unpack 32-byte header (Big-Endian)
        # Offset 0: magic (4s)
        # Offset 4: version (B), encoding (B), channels (B), flags (B)
        # Offset 8: sample_rate (I), samples_per_frame (H), reserved (H)
        # Offset 16: sequence (I), timestamp (d)
        # Offset 28: session_id_hash (I)
        try:
            magic, version, encoding, channels, flags, sample_rate, samples_per_frame, reserved, sequence, timestamp, sess_hash = struct.unpack(
                ">4sBBBB IHH Id I",
                raw_bytes[:SAM1_HEADER_SIZE]
            )
        except Exception as exc:
            return False, f"Header unpack error: {exc}"

        if magic != b"SAM1":
            return False, f"Invalid protocol magic: {magic}"

        if version != 1:
            return False, f"Unsupported protocol version: {version}"

        if sample_rate != EXPECTED_SAMPLE_RATE:
            return False, f"Unsupported sample rate: {sample_rate} (expected {EXPECTED_SAMPLE_RATE})"

        if channels != EXPECTED_CHANNELS:
            return False, f"Unsupported channels: {channels} (expected {EXPECTED_CHANNELS})"

        if samples_per_frame != EXPECTED_SAMPLES_PER_FRAME:
            return False, f"Unsupported frame sample count: {samples_per_frame} (expected {EXPECTED_SAMPLES_PER_FRAME})"

        expected_payload = samples_per_frame * 2
        payload_bytes = raw_bytes[SAM1_HEADER_SIZE:]
        if len(payload_bytes) < expected_payload:
            return False, f"Payload truncated ({len(payload_bytes)} < {expected_payload} bytes)"

        # Session tracking & stale frame protection
        if session_id:
            with self._lock:
                sess_state = self._sessions.get(session_id)
                if sess_state:
                    if sess_hash:
                        from services.audio.audio_protocol import hash_string_to_uint32
                        if sess_hash != hash_string_to_uint32(session_id):
                            return False, "Stale or mismatched session hash on SAM1 audio frame"
                    _, gap, resumed_from_mute = sess_state.record_frame(sequence)
                    sess_state.total_samples_received += int(samples_per_frame)
                    if resumed_from_mute:
                        logger.info(
                            f"[AUDIO_INGRESS] Resumed audio stream after intentional mute suspension (seq={sequence})."
                        )
                    elif gap > 0:
                        logger.warning(f"[AUDIO_INGRESS] Dropped frames detected: gap={gap} seq={sequence}")

        # Decode PCM16 Little-Endian to normalized Float32 [-1.0, 1.0]
        pcm16 = np.frombuffer(payload_bytes[:expected_payload], dtype=np.int16)
        float32_frame = pcm16.astype(np.float32) / 32768.0

        # Compute RMS and privacy-safe signal integrity stats
        rms = float(np.sqrt(np.mean(float32_frame ** 2))) if len(float32_frame) > 0 else 0.0
        now_mono = time.monotonic()
        sess_interval_ms = 0.0
        if session_id:
            with self._lock:
                st = self._sessions.get(session_id)
                if st is not None:
                    sess_interval_ms = st.last_interval_ms

        try:
            from services.audio.audio_utils import compute_pcm_signal_stats
            sig = compute_pcm_signal_stats(pcm16, sample_rate=sample_rate, channels=channels)
            sig["sequence"] = int(sequence)
            sig["interval_ms"] = round(sess_interval_ms, 2)
            self._last_signal_snapshot = sig
            if (now_mono - self._last_signal_log_mono) >= 5.0:
                self._last_signal_log_mono = now_mono
                logger.info(
                    f"[AUDIO_INGRESS_SIGNAL] seq={sequence} interval_ms={sig['interval_ms']:.1f} "
                    f"sr={sample_rate} ch={channels} dtype=int16 samples={sig['sample_count']} "
                    f"rms={sig['rms']:.5f} peak={sig['peak']:.5f} nz={sig['nonzero_ratio']:.3f} clip={sig['clipping_ratio']:.4f}"
                )
        except Exception:
            pass

        # Feed AudioInputRuntime frame consumers
        air = self._get_air()
        if hasattr(air, "record_ingress_signal"):
            try:
                air.record_ingress_signal(self._last_signal_snapshot)
            except Exception:
                pass
        air.feed_client_frame(float32_frame, rms, session_id=session_id)

        return True, None

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            total_received = sum(s.frames_received for s in self._sessions.values())
            total_dropped = sum(s.frames_dropped for s in self._sessions.values())
            return {
                "active_sessions": len(self._sessions),
                "total_frames_received": total_received,
                "total_frames_dropped": total_dropped,
                "sessions": [
                    {
                        "session_id": s.session_id,
                        "client_id": s.client_id,
                        "frames_received": s.frames_received,
                        "frames_dropped": s.frames_dropped,
                        "is_active": s.is_active,
                    }
                    for s in self._sessions.values()
                ],
            }


# Singleton gateway instance
_global_audio_ingress: Optional[AudioIngressGateway] = None
_ingress_lock = threading.Lock()


def get_audio_ingress_gateway() -> AudioIngressGateway:
    global _global_audio_ingress
    if _global_audio_ingress is None:
        with _ingress_lock:
            if _global_audio_ingress is None:
                _global_audio_ingress = AudioIngressGateway()
    return _global_audio_ingress

