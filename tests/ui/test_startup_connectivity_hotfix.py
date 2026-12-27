"""Focused tests for V4.1 Startup Connectivity Hotfix."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6 import QtWidgets

from providers.stt.openvino_whisper import OpenVINOWhisperSTT
from services.assistant_manager import AssistantManager
from ui.floating_dock import FloatingDockWindow


def test_whisper_cache_valid_logs_reason_and_preserves_existing_blobs(tmp_path: Path):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "config.json").write_text("{}", encoding="utf-8")

    cache_root = tmp_path / "cache"
    dev_dir = cache_root / "npu" / "model"
    dev_dir.mkdir(parents=True)
    blob_file = dev_dir / "123456.blob"
    blob_file.write_bytes(b"FAKEBLOB")

    stt = OpenVINOWhisperSTT(
        model_path=str(model_dir),
        device="NPU",
        cache_dir=str(cache_root),
        enable_cache=True,
    )
    # Missing manifest -> _is_cache_valid returns False (with log reason)
    assert stt._is_cache_valid(str(dev_dir), "NPU") is False

    # _try_load_pipeline_on_device MUST preserve existing blob and NOT wipe before trying load!
    fake_ov_genai = MagicMock()
    fake_ov_genai.WhisperPipeline.return_value = MagicMock()
    with patch.dict("sys.modules", {"openvino_genai": fake_ov_genai}), \
         patch.object(stt, "_clean_cache_dir") as mock_clean:
        ok = stt._try_load_pipeline_on_device("NPU")
        assert ok is True
        mock_clean.assert_not_called()
        assert blob_file.exists()
        assert (dev_dir / "cache_manifest.json").exists()


def test_assistant_manager_staged_readiness_projection():
    am = object.__new__(AssistantManager)
    am._tts_ready = True
    am._stt_ready = False
    am._wake_ready = False
    am._conversation_session_ready = False
    am._voice_initializing = True
    am._voice_error = ""
    r1 = am.get_startup_readiness()
    assert r1["task_services_ready"] is True
    assert r1["voice_initializing"] is True
    assert r1["voice_ready"] is False
    assert r1["fully_ready"] is False
    assert r1["voice_state_label"] == "VOICE_INITIALIZING"

    am._stt_ready = True
    am._wake_ready = True
    am._conversation_session_ready = True
    am._voice_initializing = False
    r2 = am.get_startup_readiness()
    assert r2["voice_ready"] is True
    assert r2["fully_ready"] is True
    assert r2["voice_state_label"] == "VOICE_READY"


def test_dock_shows_voice_loading_and_specific_disconnect_phases():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dock = FloatingDockWindow(client=None)
    try:
        # 1. Connected while voice initializing -> Ready (voice loading...), mic disabled, NOT Disconnected
        dock.update_from_dict({
            "state": "IDLE",
            "connected": True,
            "mic_status": "OFF",
            "readiness": {
                "task_services_ready": True,
                "voice_initializing": True,
                "voice_ready": False,
                "fully_ready": False,
            },
        })
        assert "voice loading" in dock.status_lbl.text().lower()
        assert dock.mic_btn.isEnabled() is False

        # 2. Voice ready -> mic enabled when connected
        dock.update_from_dict({
            "state": "IDLE",
            "connected": True,
            "mic_status": "OFF",
            "readiness": {
                "task_services_ready": True,
                "voice_initializing": False,
                "voice_ready": True,
                "fully_ready": True,
            },
        })
        assert dock.mic_btn.isEnabled() is True

        # 3. Specific connection diagnostic phases replace generic "Disconnected"
        dock._on_connection_changed(False)
        dock._on_connection_diagnostic("auth_rejected", "HTTP 401")
        assert dock.status_lbl.text() == "Auth rejected"
        dock._on_connection_diagnostic("backend_unreachable", "Connection refused")
        assert dock.status_lbl.text() == "Backend unreachable"
        dock._on_connection_diagnostic("ws_timeout", "timed out")
        assert dock.status_lbl.text() == "Connecting (busy)..."
    finally:
        dock.close()


def test_whisper_cache_isolates_mismatched_openvino_version(tmp_path: Path):
    import json

    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "config.json").write_text("{}", encoding="utf-8")

    cache_root = tmp_path / "cache"
    dev_dir = cache_root / "npu" / "model"
    dev_dir.mkdir(parents=True)
    orig_blob = dev_dir / "orig.blob"
    orig_blob.write_bytes(b"OV2026_3_BLOB")
    manifest = {
        "device": "NPU",
        "model_path": str(model_dir),
        "model_fingerprint": "deadbeef",
        "openvino_version": "2026.3.0-22451",
        "openvino_genai_version": "2026.3.0.0",
        "status": "VALID",
    }
    manifest_path = dev_dir / "cache_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stt = OpenVINOWhisperSTT(
        model_path=str(model_dir),
        device="NPU",
        cache_dir=str(cache_root),
        enable_cache=True,
    )
    fake_ov_genai = MagicMock()
    fake_ov_genai.WhisperPipeline.return_value = MagicMock()
    with patch.dict("sys.modules", {"openvino_genai": fake_ov_genai}), \
         patch.object(stt, "_get_openvino_versions", return_value=("2026.4.0-22959", "2026.4.0.0")), \
         patch.object(stt, "_clean_cache_dir") as mock_clean:
        ok = stt._try_load_pipeline_on_device("NPU")
        assert ok is True
        mock_clean.assert_not_called()
        # Original 2026.3.0 cache remains completely untouched!
        assert orig_blob.read_bytes() == b"OV2026_3_BLOB"
        assert json.loads(manifest_path.read_text(encoding="utf-8"))["openvino_version"] == "2026.3.0-22451"
        # Alternate version isolated to sibling dir
        assert stt.active_cache_path is not None
        assert stt.active_cache_path.endswith("__ov2026_4_0")
        assert (Path(stt.active_cache_path) / "cache_manifest.json").exists()


def test_dock_state_uses_assistant_instance_singleton():
    from pathlib import Path

    router_src = Path("server/router.py").read_text(encoding="utf-8")
    assert "_global_assistant_manager" not in router_src
    assert 'getattr(am_mod, "_assistant_instance", None)' in router_src
