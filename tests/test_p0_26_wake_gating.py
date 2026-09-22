"""Focused P0.26 wake-confirmation boundary tests."""

from pathlib import Path

from wakeword.engine import is_confirmed_wake_phrase, is_hey_sam_match


def test_only_exact_configured_phrase_confirms_wake():
    assert is_confirmed_wake_phrase("hey sam") is True
    assert is_confirmed_wake_phrase("  HEY   SAM  ") is True
    assert is_confirmed_wake_phrase("sam") is False
    assert is_confirmed_wake_phrase("hello sam") is False
    assert is_confirmed_wake_phrase("hey same") is False
    assert is_confirmed_wake_phrase("okay sam") is False


def test_passive_matching_remains_distinct_from_confirmation_boundary():
    assert is_hey_sam_match("sam") is False
    assert is_hey_sam_match("hello sam") is False
    assert is_confirmed_wake_phrase("sam") is False


def test_p025_heartbeat_normalization_remains_present():
    source = Path("wakeword/engine.py").read_text(encoding="utf-8")
    assert "np.asarray(heartbeat_samples)" in source
    assert ".reshape(-1).astype(np.float32" in source