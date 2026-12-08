"""Phase 9R-C0 tests for TTS diagnostic WAV capture privacy & artifact control."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np

from interaction.voice.tts import _capture_p019_pcm, resolve_audio_debug_dir
from services.audio.audio_output import AudioOutput


def test_default_tts_and_audio_output_create_zero_wav_files(tmp_path, monkeypatch):
    """Default mode (no SAM_DEBUG_AUDIO_DUMP=1) never writes debug WAV files to CWD or temp."""
    monkeypatch.delenv("SAM_DEBUG_AUDIO_DUMP", raising=False)
    monkeypatch.setenv("SAM_DEBUG_AUDIO_DIR", str(tmp_path / "diag_audio"))
    monkeypatch.chdir(tmp_path)

    samples = np.zeros(1600, dtype=np.float32)
    _capture_p019_pcm("SAM-AUDIO-TEST-1", samples, 24000, 1)

    assert not (tmp_path / "debug_p019_exact_production_pcm.wav").exists()
    assert not (tmp_path / "diag_audio").exists()
    assert list(tmp_path.rglob("*.wav")) == []

    # Also test AudioOutput._execute_playback with mocked WASAPI device and stream (no live audio hardware)
    from types import SimpleNamespace
    import sys

    ao = AudioOutput()
    ao._device_info = SimpleNamespace(
        device_index=0,
        name="Mock Speaker",
        host_api="Windows WASAPI",
        sample_rate=48000,
        channels=2,
    )
    fake_sd = SimpleNamespace(OutputStream=lambda **kw: type("S", (), {
        "__enter__": lambda s: s,
        "__exit__": lambda s, *a: None,
        "write": lambda s, b: None,
        "stop": lambda s: None,
    })())
    with patch.dict(sys.modules, {"sounddevice": fake_sd}):
        ao._execute_playback(samples, sample_rate=24000, channels=1, request_id="REQ-1", audio_test_id="TEST-20")
    assert list(tmp_path.rglob("*.wav")) == []


def test_explicit_debug_audio_dump_writes_only_to_isolated_dir(tmp_path, monkeypatch):
    """SAM_DEBUG_AUDIO_DUMP=1 writes WAV captures only under configured isolated dir, never repo root."""
    diag_dir = tmp_path / "isolated_diag"
    repo_root = Path(__file__).resolve().parents[2]
    before_root_wavs = set(repo_root.glob("debug_*.wav"))

    monkeypatch.setenv("SAM_DEBUG_AUDIO_DUMP", "1")
    monkeypatch.setenv("SAM_DEBUG_AUDIO_DIR", str(diag_dir))
    monkeypatch.chdir(tmp_path)

    assert Path(resolve_audio_debug_dir()).resolve() == diag_dir.resolve()
    samples = np.ones(800, dtype=np.float32) * 0.1
    _capture_p019_pcm("SAM-AUDIO-TEST-2", samples, 24000, 1)

    written = list(diag_dir.glob("debug_p019_*.wav"))
    assert len(written) == 1
    assert set(repo_root.glob("debug_*.wav")) == before_root_wavs


def test_audio_dump_write_failure_does_not_crash_tts(tmp_path, monkeypatch):
    """Errors during optional diagnostic WAV write are caught and do not crash playback."""
    monkeypatch.setenv("SAM_DEBUG_AUDIO_DUMP", "1")
    monkeypatch.setenv("SAM_DEBUG_AUDIO_DIR", str(tmp_path / "diag_fail"))

    samples = np.ones(400, dtype=np.float32) * 0.1
    with patch("wave.open", side_effect=OSError("disk full")):
        _capture_p019_pcm("SAM-AUDIO-TEST-3", samples, 24000, 1)
