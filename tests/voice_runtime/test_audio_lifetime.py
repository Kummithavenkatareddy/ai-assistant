"""Regression tests for the AudioOutput PCM lifetime contract."""

import pytest

from voice_runtime.audio_output import (
    PLAYBACK_SAFETY_MARGIN_SECONDS,
    minimum_playback_lifetime_seconds,
)


def test_production_pcm_lifetime_includes_safety_margin():
    lifetime = minimum_playback_lifetime_seconds(74752, 24000)

    assert lifetime == pytest.approx(3.114667 + PLAYBACK_SAFETY_MARGIN_SECONDS, abs=1e-6)


def test_short_pcm_lifetime_is_derived_from_frames():
    lifetime = minimum_playback_lifetime_seconds(2400, 24000)

    assert lifetime == pytest.approx(0.1 + PLAYBACK_SAFETY_MARGIN_SECONDS, abs=1e-6)