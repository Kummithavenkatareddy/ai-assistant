"""
SAM Binary Audio Protocol (Python Implementation).

Defines framing for:
- SAM1: Client -> Backend Audio Input (16kHz mono PCM16)
- SAM2: Backend -> Client Audio Output / TTS Chunks (PCM16 or Float32)
"""

from __future__ import annotations

import struct
import time
from typing import Tuple, Optional
import numpy as np

SAM1_MAGIC = b"SAM1"
SAM2_MAGIC = b"SAM2"
PROTOCOL_VERSION = 1

ENCODING_PCM_S16LE = 1
ENCODING_PCM_F32LE = 2

HEADER_SIZE = 32


def hash_string_to_uint32(s: str) -> int:
    h = 5381
    for char in s:
        h = (((h << 5) + h) + ord(char)) & 0xFFFFFFFF
    return h


def pack_audio_output_chunk(
    pcm: np.ndarray,
    chunk_index: int,
    is_last: bool,
    sample_rate: int = 24000,
    channels: int = 1,
    request_id: str = "",
    encoding: int = ENCODING_PCM_S16LE,
) -> bytes:
    """
    Packs a PCM audio chunk into a binary SAM2 WebSocket frame.
    Header is 32 bytes (Big-Endian).
    """
    # Prepare payload bytes
    if encoding == ENCODING_PCM_S16LE:
        if np.issubdtype(pcm.dtype, np.floating):
            clamped = np.clip(pcm, -1.0, 1.0)
            int16_pcm = (clamped * 32767.0).astype(np.int16)
            payload = int16_pcm.tobytes()
        elif pcm.dtype == np.int16:
            payload = pcm.tobytes()
        else:
            payload = pcm.astype(np.int16).tobytes()
    else:
        float32_pcm = pcm.astype(np.float32)
        payload = float32_pcm.tobytes()

    sample_count = len(pcm)
    timestamp = time.time()
    req_hash = hash_string_to_uint32(request_id)

    # Header:
    # 0..4:   magic (4s) -> b"SAM2"
    # 4..8:   version (B), encoding (B), channels (B), is_last (B)
    # 8..12:  sample_rate (I)
    # 12..16: chunk_index (I)
    # 16..20: sample_count (I)
    # 20..28: timestamp (d)
    # 28..32: req_hash (I)
    header = struct.pack(
        ">4sBBBBIII d I",
        SAM2_MAGIC,
        PROTOCOL_VERSION,
        encoding,
        channels,
        1 if is_last else 0,
        sample_rate,
        chunk_index,
        sample_count,
        timestamp,
        req_hash,
    )
    return header + payload


def pack_audio_input_frame(
    pcm16: np.ndarray,
    sequence: int,
    *,
    session_id: str = "",
    sample_rate: int = 16000,
    channels: int = 1,
    flags: int = 0,
    timestamp: Optional[float] = None,
) -> bytes:
    """Pack a 16kHz mono PCM16 audio frame into a 32-byte Big-Endian SAM1 WebSocket packet."""
    arr = np.asarray(pcm16, dtype=np.int16)
    samples_per_frame = int(arr.size)
    ts = float(time.time() if timestamp is None else timestamp)
    sess_hash = hash_string_to_uint32(session_id) if session_id else 0
    header = struct.pack(
        ">4sBBBB IHH Id I",
        SAM1_MAGIC,
        PROTOCOL_VERSION,
        ENCODING_PCM_S16LE,
        int(channels),
        int(flags),
        int(sample_rate),
        samples_per_frame,
        0,
        int(sequence) & 0xFFFFFFFF,
        ts,
        sess_hash,
    )
    return header + arr.tobytes()


def unpack_audio_input_frame(raw_bytes: bytes) -> Optional[Tuple[dict, np.ndarray]]:
    """
    Unpacks a binary SAM1 WebSocket audio input frame.
    Returns: (metadata_dict, pcm16_numpy_array) or None if invalid.
    """
    if len(raw_bytes) < HEADER_SIZE:
        return None

    try:
        magic, version, encoding, channels, flags, sample_rate, samples_per_frame, reserved, sequence, timestamp, sess_hash = struct.unpack(
            ">4sBBBB IHH Id I",
            raw_bytes[:HEADER_SIZE]
        )
    except Exception:
        return None

    if magic != SAM1_MAGIC or version != PROTOCOL_VERSION:
        return None

    payload = raw_bytes[HEADER_SIZE:]
    expected_bytes = samples_per_frame * 2
    if len(payload) < expected_bytes:
        return None

    pcm16 = np.frombuffer(payload[:expected_bytes], dtype=np.int16)
    meta = {
        "magic": magic,
        "version": version,
        "encoding": encoding,
        "channels": channels,
        "flags": flags,
        "sample_rate": sample_rate,
        "samples_per_frame": samples_per_frame,
        "sequence": sequence,
        "timestamp": timestamp,
        "session_id_hash": sess_hash,
    }
    return meta, pcm16


class UnpackedOutputChunk:
    def __init__(self, header: dict, pcm: np.ndarray):
        self.header = type("Header", (), header)()
        self.pcm = pcm


def unpack_audio_output_chunk(raw_bytes: bytes) -> Optional[UnpackedOutputChunk]:
    """
    Unpacks a binary SAM2 WebSocket audio output chunk.
    Returns: UnpackedOutputChunk with .header and .pcm attributes, or None if invalid.
    """
    if len(raw_bytes) < HEADER_SIZE:
        return None

    try:
        magic, version, encoding, channels, is_last, sample_rate, chunk_index, sample_count, timestamp, req_hash = struct.unpack(
            ">4sBBBBIII d I",
            raw_bytes[:HEADER_SIZE]
        )
    except Exception:
        return None

    if magic != SAM2_MAGIC or version != PROTOCOL_VERSION:
        return None

    payload = raw_bytes[HEADER_SIZE:]
    if encoding == ENCODING_PCM_S16LE:
        pcm = np.frombuffer(payload, dtype=np.int16)
    else:
        pcm = np.frombuffer(payload, dtype=np.float32)

    header = {
        "magic": magic,
        "version": version,
        "encoding": encoding,
        "channels": channels,
        "isLastChunk": bool(is_last),
        "sampleRate": sample_rate,
        "chunkIndex": chunk_index,
        "sampleCount": sample_count,
        "timestamp": timestamp,
        "requestIdHash": req_hash,
    }
    return UnpackedOutputChunk(header=header, pcm=pcm)
