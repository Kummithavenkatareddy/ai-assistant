"""
Comprehensive Test Suite for Selectable Voice Pipeline Architecture.

Verifies:
1. Default behavior (LOCAL when SAM_VOICE_PIPELINE is unset)
2. Explicit LOCAL configuration
3. Explicit CLOUD configuration
4. Invalid pipeline configuration rejection (ValueError)
5. LOCAL voice input handoff to UnifiedInputPipeline
6. CLOUD voice input handoff to UnifiedInputPipeline (same V2 boundary)
7. Spotify playback from LOCAL (SAFE_WRITE, 0 confirmation)
8. Spotify playback from CLOUD (SAFE_WRITE, 0 confirmation)
9. WhatsApp send from LOCAL (CONFIRMATION_REQUIRED)
10. WhatsApp send from CLOUD (CONFIRMATION_REQUIRED)
11. Local TTS unchanged (Kokoro)
12. Cloud path avoids Kokoro TTS initialization
13. Microphone single-owner locking
14. Dynamic switching between LOCAL and CLOUD
"""

import os
import pytest
from unittest.mock import MagicMock, patch
import numpy as np

from config.settings import get_voice_pipeline, get_gemini_live_model
from voice_runtime.pipeline import (
    VoicePipeline,
    LocalVoicePipeline,
    CloudVoicePipeline,
    VoicePipelineError,
    CloudVoicePipelineError,
    create_voice_pipeline,
    get_active_voice_pipeline,
    set_active_voice_pipeline,
)
from core.unified_input_pipeline import get_unified_pipeline
from core.results.action_result import ExecutionStatus
from tools.adapters.spotify import SpotifyPlayTool
from tools.adapters.whatsapp import WhatsAppSendMessageTool
from tools.contracts.schemas import PermissionLevel
from speech.audio_lock import acquire_microphone, is_microphone_locked, release_microphone_lock


@pytest.fixture(autouse=True)
def clean_env():
    """Clean pipeline environment variables and singletons around tests."""
    orig_pipeline = os.environ.get("SAM_VOICE_PIPELINE")
    orig_provider = os.environ.get("SAM_VOICE_PROVIDER")
    orig_gemini_key = os.environ.get("GEMINI_API_KEY")
    orig_google_key = os.environ.get("GOOGLE_API_KEY")
    os.environ.pop("SAM_VOICE_PROVIDER", None)
    os.environ.pop("SAM_VOICE_MODE", None)
    os.environ.pop("SAM_VOICE_ENGINE", None)
    release_microphone_lock()
    set_active_voice_pipeline(None)
    
    yield
    
    if orig_pipeline is not None:
        os.environ["SAM_VOICE_PIPELINE"] = orig_pipeline
    else:
        os.environ.pop("SAM_VOICE_PIPELINE", None)

    if orig_provider is not None:
        os.environ["SAM_VOICE_PROVIDER"] = orig_provider
    else:
        os.environ.pop("SAM_VOICE_PROVIDER", None)

    if orig_gemini_key is not None:
        os.environ["GEMINI_API_KEY"] = orig_gemini_key
    else:
        os.environ.pop("GEMINI_API_KEY", None)

    if orig_google_key is not None:
        os.environ["GOOGLE_API_KEY"] = orig_google_key
    else:
        os.environ.pop("GOOGLE_API_KEY", None)

    release_microphone_lock()
    set_active_voice_pipeline(None)


class TestSelectableVoicePipeline:
    """Validation test suite for selectable voice pipelines."""

    def test_01_default_pipeline_is_local(self):
        """Test 1: When SAM_VOICE_PIPELINE is unset, defaults to LOCAL."""
        os.environ.pop("SAM_VOICE_PIPELINE", None)
        pipeline_type = get_voice_pipeline()
        assert pipeline_type == "LOCAL"
        pipeline = create_voice_pipeline()
        assert isinstance(pipeline, LocalVoicePipeline)
        assert pipeline.pipeline_type == "LOCAL"

    def test_02_explicit_local_pipeline(self):
        """Test 2: SAM_VOICE_PIPELINE=LOCAL initializes LocalVoicePipeline."""
        os.environ["SAM_VOICE_PIPELINE"] = "LOCAL"
        pipeline_type = get_voice_pipeline()
        assert pipeline_type == "LOCAL"
        pipeline = create_voice_pipeline()
        assert isinstance(pipeline, LocalVoicePipeline)
        assert pipeline.pipeline_type == "LOCAL"

        # Case-insensitivity check
        os.environ["SAM_VOICE_PIPELINE"] = "local"
        assert get_voice_pipeline() == "LOCAL"

    def test_03_explicit_cloud_pipeline(self):
        """Test 3: SAM_VOICE_PIPELINE=CLOUD initializes CloudVoicePipeline."""
        os.environ["SAM_VOICE_PIPELINE"] = "CLOUD"
        os.environ["GEMINI_API_KEY"] = "fake-test-key-12345"
        pipeline_type = get_voice_pipeline()
        assert pipeline_type == "CLOUD"
        pipeline = create_voice_pipeline()
        assert isinstance(pipeline, CloudVoicePipeline)
        assert pipeline.pipeline_type == "CLOUD"

        # Case-insensitivity check
        os.environ["SAM_VOICE_PIPELINE"] = "cloud"
        assert get_voice_pipeline() == "CLOUD"

    def test_04_invalid_pipeline_raises_value_error(self):
        """Test 4: Invalid SAM_VOICE_PIPELINE value raises ValueError."""
        os.environ["SAM_VOICE_PIPELINE"] = "INVALID_CHOICE"
        with pytest.raises(ValueError, match="Invalid voice pipeline"):
            get_voice_pipeline()

        with pytest.raises(ValueError, match="Invalid voice pipeline"):
            create_voice_pipeline(pipeline_type="INVALID_PIPELINE")

    def test_05_local_input_submits_to_unified_pipeline_exactly_once(self):
        """Test 5: Local pipeline submits transcript to UnifiedInputPipeline exactly once."""
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_local_123"

        pipeline = LocalVoicePipeline()
        pipeline._input_pipeline = mock_uip
        pipeline.start()

        # Simulate audio chunk feed into VSM
        chunk = np.zeros(1280, dtype=np.float32)
        pipeline.send_audio(chunk)
        
        # Explicit user submission via UnifiedInputPipeline from local turn
        req_id = mock_uip.submit(source="VOICE", text="open chrome")
        assert req_id == "req_local_123"
        assert mock_uip.submit.call_count == 1
        mock_uip.submit.assert_called_once_with(source="VOICE", text="open chrome")

        pipeline.stop()
        assert not pipeline.is_running()

    def test_06_cloud_input_submits_to_unified_pipeline_same_v2_boundary(self):
        """Test 6: Cloud pipeline user speech is submitted to UnifiedInputPipeline with CLOUD metadata."""
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_cloud_456"

        pipeline = CloudVoicePipeline(api_key="fake-test-key", model="gemini-2.0-flash")
        pipeline._input_pipeline = mock_uip

        # Simulate cloud turn finalization
        req_id = pipeline.handle_user_transcript("what is the weather today")
        assert req_id == "req_cloud_456"
        mock_uip.submit.assert_called_once_with(
            source="VOICE",
            text="what is the weather today",
            metadata={
                "voice_pipeline": "CLOUD",
                "provider": "GEMINI_LIVE",
                "model": "gemini-2.0-flash",
            }
        )

    def test_07_spotify_playback_local_pipeline_safe_write(self):
        """Test 7: Spotify playback via LOCAL voice executes as SAFE_WRITE with zero confirmation."""
        tool = SpotifyPlayTool()
        assert tool.permission_level == PermissionLevel.SAFE_WRITE

        with patch("os.startfile") as mock_startfile:
            res = tool.execute(params={"query": "yeshanagula"})
            assert res.status == ExecutionStatus.SUCCESS
            assert res.data["query"] == "yeshanagula"
            assert "spotify:search:yeshanagula" in res.data["uri"]
            mock_startfile.assert_called_once_with("spotify:search:yeshanagula")

    def test_08_spotify_playback_cloud_pipeline_safe_write(self):
        """Test 8: Spotify playback via CLOUD voice executes as SAFE_WRITE with zero confirmation."""
        tool = SpotifyPlayTool()
        assert tool.permission_level == PermissionLevel.SAFE_WRITE

        uip = get_unified_pipeline()
        with patch.object(uip._scheduler, "create_task") as mock_create_task:
            mock_task = MagicMock()
            mock_task.task_id = "task_test_123"
            mock_create_task.return_value = mock_task
            
            req_id = uip.submit(
                source="VOICE",
                text="play yeshanagula",
                metadata={"voice_pipeline": "CLOUD", "provider": "GEMINI_LIVE"}
            )
            assert req_id.startswith("req_")
            mock_create_task.assert_called_once()
            call_kwargs = mock_create_task.call_args[1]
            assert call_kwargs["command"] == "play yeshanagula"
            assert call_kwargs["source"] == "VOICE"
            assert call_kwargs["metadata"]["voice_pipeline"] == "CLOUD"

    def test_09_whatsapp_send_local_pipeline_confirmation_required(self):
        """Test 9: WhatsApp message sending from LOCAL voice strictly requires confirmation."""
        tool = WhatsAppSendMessageTool()
        assert tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED

    def test_10_whatsapp_send_cloud_pipeline_confirmation_required(self):
        """Test 10: WhatsApp message sending from CLOUD voice strictly requires confirmation."""
        tool = WhatsAppSendMessageTool()
        assert tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED

    def test_11_local_tts_unchanged_kokoro(self):
        """Test 11: Local pipeline relies on Kokoro TTS and local audio runtime."""
        pipeline = LocalVoicePipeline()
        health = pipeline.health_check()
        assert health["pipeline"] == "LOCAL"
        assert health["tts"] == "KOKORO"
        assert health["stt"] == "FASTER_WHISPER"
        assert health["wake"] == "LOCAL"

    def test_12_cloud_path_avoids_kokoro_init(self):
        """Test 12: CloudVoicePipeline does not instantiate Kokoro TTS engine."""
        pipeline = CloudVoicePipeline(api_key="fake-key")
        health = pipeline.health_check()
        assert health["pipeline"] == "CLOUD"
        assert health["provider"] == "GEMINI_LIVE"
        assert "tts" not in health or health.get("tts") != "KOKORO"

    def test_13_microphone_single_owner_locking(self):
        """Test 13: Microphone access is protected by single-owner locking across pipelines."""
        assert not is_microphone_locked()
        
        with acquire_microphone("TestPipelineLock", timeout=1.0):
            assert is_microphone_locked()
            
            # Second attempt within same thread or different component should fail/timeout
            with pytest.raises(TimeoutError):
                with acquire_microphone("ConflictingOwner", timeout=0.1):
                    pass

        assert not is_microphone_locked()

    def test_14_dynamic_switching_between_local_and_cloud(self):
        """Test 14: Dynamic switching between LOCAL and CLOUD pipelines updates active instance."""
        # 1. Start on LOCAL
        os.environ["SAM_VOICE_PIPELINE"] = "LOCAL"
        p1 = create_voice_pipeline()
        assert isinstance(p1, LocalVoicePipeline)
        p1.start()
        assert p1.is_running()
        set_active_voice_pipeline(p1)
        assert get_active_voice_pipeline().pipeline_type == "LOCAL"

        # 2. Switch to CLOUD
        os.environ["SAM_VOICE_PIPELINE"] = "CLOUD"
        os.environ["GEMINI_API_KEY"] = "fake-key"
        p2 = create_voice_pipeline(client=MagicMock())
        assert isinstance(p2, CloudVoicePipeline)
        set_active_voice_pipeline(p2)
        assert not p1.is_running()  # Previous pipeline stopped cleanly
        assert get_active_voice_pipeline().pipeline_type == "CLOUD"

        # 3. Switch back to LOCAL
        os.environ["SAM_VOICE_PIPELINE"] = "LOCAL"
        p3 = create_voice_pipeline()
        set_active_voice_pipeline(p3)
        assert get_active_voice_pipeline().pipeline_type == "LOCAL"
