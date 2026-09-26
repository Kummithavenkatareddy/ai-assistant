"""
Tests for Sam UI Control Center Settings Page integration with ConfigManager.
"""

import os
import sys
import threading
from unittest.mock import MagicMock, patch
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from ui.window import SamMainWindow
from services.config_manager import ConfigManager


@pytest.fixture
def mock_assistant_manager(tmp_path):
    mock = MagicMock()
    mock.shutdown_event = threading.Event()
    # Populate a real temporary config dir
    config_dir = tmp_path / "config"
    config_dir.mkdir()

    import shutil
    src_dir = os.path.abspath("config")
    for fname in ["settings.json", "models_config.json", "config_schema.json", "apps.json"]:
        src_path = os.path.join(src_dir, fname)
        dst_path = os.path.join(str(config_dir), fname)
        if os.path.exists(src_path):
            shutil.copyfile(src_path, dst_path)

    mock.config = ConfigManager(config_dir=str(config_dir))
    return mock


def test_ui_settings_page_reads_and_writes_via_config_manager(mock_assistant_manager, monkeypatch):
    """Verifies UI Control Center reads from and writes to ConfigManager."""
    # Isolate environment mutations
    orig_env = os.environ.copy()
    try:
        with patch("PySide6.QtWidgets.QMainWindow.show"):
            win = SamMainWindow(assistant_manager=mock_assistant_manager, auto_start_telemetry=False)

        assert win.config_manager is mock_assistant_manager.config

        # 1. Initial values reflect config
        assert win.rb_voice_local.isChecked() is True
        assert win.rb_voice_sarvam.isChecked() is False
        assert win.spin_wake_threshold.value() == 0.50
        assert win.spin_conv_timeout.value() == 10.0

        # 2. Modify settings in UI
        win.rb_voice_sarvam.setChecked(True)
        win.rb_llm_openrouter.setChecked(True)
        win.spin_conv_timeout.setValue(14.0)
        win.spin_wake_threshold.setValue(0.65)
        win.txt_wake_phrase.setText("hey sam")
        win.txt_fallback_order.setText("OPENROUTER, GEMINI")

        # 3. Click Save & Apply
        win.btn_save_settings.click()
        app.processEvents()

        # 4. Verify ConfigManager and underlying disk settings updated
        assert win.config_manager.get_voice_provider() == "SARVAM"
        assert win.config_manager.get_llm_provider() == "OPENROUTER"
        assert win.config_manager.get_conversation_timeout() == 14.0
        assert win.config_manager.get_wakeword_settings()["wake_threshold"] == 0.65
        assert "Settings saved via ConfigManager" in win.lbl_save_status.text()
    finally:
        os.environ.clear()
        os.environ.update(orig_env)
