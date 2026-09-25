"""
Audio File and Dataset Evaluator for Wake-Word Testing.

Evaluates audio clips (WAV format) against hey_sam.onnx through the exact same
inference chunking path used in live streaming. Computes score metrics and records
results to wakeword_results.csv.
"""

from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
import os
import wave

import numpy as np

try:
    from scipy.signal import resample_poly
except ImportError:
    resample_poly = None

from config import (
    SAMPLE_RATE,
    CHANNELS,
    SAMPLE_WIDTH,
    CHUNK_SAMPLES,
    DEFAULT_THRESHOLD,
    RECORDINGS_DIR,
)
from wakeword_model import WakeWordModelTester
from result_logger import log_result


def load_and_preprocess_wav(wav_path: Path) -> Tuple[np.ndarray, float, Dict[str, Any]]:
    """
    Load a WAV file, validate format, and convert to 16,000 Hz mono 16-bit PCM
    in memory without modifying the original file on disk.

    Returns:
        (audio_int16, duration_seconds, original_metadata)
    """
    wav_path = Path(wav_path).resolve()
    if not wav_path.exists():
        raise FileNotFoundError(f"Audio file not found: {wav_path}")

    with wave.open(str(wav_path), "rb") as wf:
        orig_channels = wf.getnchannels()
        orig_sampwidth = wf.getsampwidth()
        orig_framerate = wf.getframerate()
        n_frames = wf.getnframes()
        raw_frames = wf.readframes(n_frames)

    duration_sec = n_frames / float(orig_framerate) if orig_framerate > 0 else 0.0

    meta = {
        "channels": orig_channels,
        "sample_width_bytes": orig_sampwidth,
        "sample_rate": orig_framerate,
        "total_frames": n_frames,
        "duration_sec": duration_sec,
    }

    # Interpret raw bytes based on sample width
    if orig_sampwidth == 2:
        audio = np.frombuffer(raw_frames, dtype=np.int16)
    elif orig_sampwidth == 1:
        # 8-bit unsigned PCM
        raw_u8 = np.frombuffer(raw_frames, dtype=np.uint8)
        audio = ((raw_u8.astype(np.float32) - 128.0) * 256.0).astype(np.int16)
    elif orig_sampwidth == 4:
        # 32-bit int
        raw_32 = np.frombuffer(raw_frames, dtype=np.int32)
        audio = (raw_32 / 65536.0).astype(np.int16)
    else:
        raise ValueError(
            f"Unsupported WAV sample width: {orig_sampwidth * 8}-bit. Expected 16-bit PCM."
        )

    # Convert to mono if multi-channel
    if orig_channels > 1:
        if len(audio) % orig_channels == 0:
            audio = audio.reshape(-1, orig_channels).mean(axis=1).astype(np.int16)
        else:
            audio = audio[: (len(audio) // orig_channels) * orig_channels]
            audio = audio.reshape(-1, orig_channels).mean(axis=1).astype(np.int16)

    # Resample to 16,000 Hz if necessary
    if orig_framerate != SAMPLE_RATE:
        if resample_poly is not None:
            from math import gcd
            g = gcd(orig_framerate, SAMPLE_RATE)
            up = SAMPLE_RATE // g
            down = orig_framerate // g
            resampled = resample_poly(audio.astype(np.float32), up, down)
            audio = np.clip(resampled, -32768, 32767).astype(np.int16)
        else:
            # Linear interpolation
            target_len = int(duration_sec * SAMPLE_RATE)
            old_indices = np.linspace(0, len(audio) - 1, len(audio))
            new_indices = np.linspace(0, len(audio) - 1, target_len)
            resampled = np.interp(new_indices, old_indices, audio)
            audio = np.clip(resampled, -32768, 32767).astype(np.int16)

    return audio, duration_sec, meta


def evaluate_audio_data(
    audio_int16: np.ndarray,
    duration_sec: float,
    model_tester: WakeWordModelTester,
    threshold: float = DEFAULT_THRESHOLD,
    chunk_size: int = CHUNK_SAMPLES,
) -> Dict[str, Any]:
    """
    Feeds audio samples through the wake-word model in consecutive chunks
    simulating live streaming. Computes score statistics and threshold crossings.
    """
    model_tester.reset()

    scores: List[float] = []
    threshold_crossings = 0
    in_candidate_state = False

    # Pad with zeros at the end if needed so full chunks are processed
    remainder = len(audio_int16) % chunk_size
    if remainder > 0:
        audio_int16 = np.pad(audio_int16, (0, chunk_size - remainder), mode="constant")

    num_chunks = len(audio_int16) // chunk_size

    for i in range(num_chunks):
        chunk = audio_int16[i * chunk_size : (i + 1) * chunk_size]
        score = model_tester.predict(chunk)
        scores.append(score)

        if score >= threshold:
            if not in_candidate_state:
                threshold_crossings += 1
                in_candidate_state = True
        else:
            in_candidate_state = False

    scores_arr = np.array(scores) if scores else np.array([0.0])
    max_score = float(scores_arr.max())
    mean_score = float(scores_arr.mean())
    min_score = float(scores_arr.min())

    return {
        "duration_sec": duration_sec,
        "total_chunks": num_chunks,
        "max_score": max_score,
        "mean_score": mean_score,
        "min_score": min_score,
        "threshold": threshold,
        "threshold_crossings": threshold_crossings,
        "detected": max_score >= threshold,
        "scores": scores,
    }


def evaluate_wav_file(
    wav_path: Path,
    model_tester: WakeWordModelTester,
    label: str = "unlabeled",
    threshold: float = DEFAULT_THRESHOLD,
    save_to_csv: bool = True,
) -> Dict[str, Any]:
    """
    Evaluates a single WAV file against hey_sam.onnx.
    """
    wav_path = Path(wav_path).resolve()
    audio, duration_sec, meta = load_and_preprocess_wav(wav_path)
    res = evaluate_audio_data(audio, duration_sec, model_tester, threshold=threshold)

    print("\n" + "-" * 50)
    print(f"EVALUATION: {wav_path.name}")
    print("-" * 50)
    print(f"Original Audio:     {meta['sample_rate']} Hz, {meta['channels']} ch, {meta['sample_width_bytes']*8}-bit PCM")
    print(f"Duration:           {duration_sec:.2f} s ({res['total_chunks']} inference chunks)")
    print(f"Test Label:         {label}")
    print(f"Maximum Score:      {res['max_score']:.4f}")
    print(f"Mean Score:         {res['mean_score']:.4f}")
    print(f"Minimum Score:      {res['min_score']:.4f}")
    print(f"Threshold:          {threshold:.2f}")
    print(f"Crossings (>= thr): {res['threshold_crossings']}")
    print(f"Detected:           {'YES [EXPERIMENTAL WAKE CANDIDATE]' if res['detected'] else 'NO'}")
    print("-" * 50)

    if save_to_csv:
        log_result(
            label=label,
            audio_file=wav_path.name,
            duration_sec=duration_sec,
            max_score=res["max_score"],
            mean_score=res["mean_score"],
            threshold=threshold,
            threshold_crossings=res["threshold_crossings"],
        )
        print(f"Logged result to wakeword_results.csv")

    return res


def evaluate_directory_or_file(
    target_path: Path,
    model_tester: WakeWordModelTester,
    label: Optional[str] = None,
    threshold: float = DEFAULT_THRESHOLD,
) -> None:
    """
    Evaluates a WAV file or all WAV files in a directory.
    """
    target_path = Path(target_path).resolve()
    if not target_path.exists():
        candidate = RECORDINGS_DIR / target_path.name
        if candidate.exists():
            target_path = candidate

    if target_path.is_file():
        eff_label = label if label else target_path.stem
        evaluate_wav_file(target_path, model_tester, label=eff_label, threshold=threshold)
        return

    if target_path.is_dir():
        wav_files = sorted(list(target_path.glob("*.wav")))
        if not wav_files:
            print(f"No .wav files found in: {target_path}")
            return

        print(f"Found {len(wav_files)} WAV files in {target_path}. Evaluating sequentially...")
        for wf in wav_files:
            eff_label = label if label else wf.stem
            evaluate_wav_file(wf, model_tester, label=eff_label, threshold=threshold)
        return

    # List available files for helpful feedback
    avail = list(RECORDINGS_DIR.glob("*.wav"))
    avail_str = "\n".join(f"    - {f.name}" for f in avail) if avail else "    (No WAV files in recordings/)"
    raise FileNotFoundError(
        f"Target audio file not found: {target_path}\n"
        f"Available recordings in {RECORDINGS_DIR}:\n{avail_str}"
    )
