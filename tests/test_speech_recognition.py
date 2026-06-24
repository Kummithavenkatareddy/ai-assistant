import numpy as np
from unittest.mock import MagicMock, patch
from speech.audio_utils import convert_to_mono, resample_audio, normalize_audio, trim_silence
from speech.vad import SileroVADDetector

def test_convert_to_mono():
    # Mono input should remain unchanged
    mono = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    assert np.allclose(convert_to_mono(mono), mono)

    # Stereo input should be averaged
    stereo = np.array([[1.0, 3.0], [2.0, 4.0], [3.0, 5.0]], dtype=np.float32)
    expected = np.array([2.0, 3.0, 4.0], dtype=np.float32)
    assert np.allclose(convert_to_mono(stereo), expected)

def test_resample_audio():
    # Same sample rates should return identical array
    audio = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    assert np.allclose(resample_audio(audio, 16000, 16000), audio)

    # Resample dummy data from 32000Hz to 16000Hz (should halve the length)
    audio_long = np.sin(np.linspace(0, 10, 1000)).astype(np.float32)
    resampled = resample_audio(audio_long, 32000, 16000)
    assert len(resampled) == 500
    assert resampled.dtype == np.float32

def test_normalize_audio():
    # Normalized audio peak should be exactly 0.9 (or target_peak)
    audio = np.array([0.1, -0.5, 0.2, 0.4], dtype=np.float32)
    normalized = normalize_audio(audio, target_peak=0.9)
    assert np.max(np.abs(normalized)) == 0.9
    # Zero audio should not crash and should return unchanged
    zeros = np.zeros(10, dtype=np.float32)
    assert np.allclose(normalize_audio(zeros), zeros)

@patch("silero_vad.get_speech_timestamps")
@patch("silero_vad.collect_chunks")
def test_trim_silence(mock_collect, mock_get_timestamps):
    # Dummy setup
    mock_model = MagicMock()
    audio = np.array([0.1, 0.2, 0.3], dtype=np.float32)
    
    # When no speech is detected, return empty array
    mock_get_timestamps.return_value = []
    trimmed = trim_silence(audio, model=mock_model, sampling_rate=16000)
    assert len(trimmed) == 0

    # When speech is detected
    mock_get_timestamps.return_value = [{"start": 0, "end": 2}]
    mock_collect.return_value = np.array([0.1, 0.2], dtype=np.float32)
    trimmed_active = trim_silence(audio, model=mock_model, sampling_rate=16000)
    assert len(trimmed_active) == 2
    assert np.allclose(trimmed_active, np.array([0.1, 0.2]))

@patch("speech.vad.load_silero_vad")
@patch("speech.vad.VADIterator")
def test_vad_detector_flow(mock_vad_iterator_class, mock_load_silero_vad):
    mock_iterator = MagicMock()
    mock_vad_iterator_class.return_value = mock_iterator
    
    detector = SileroVADDetector(threshold=0.5, sampling_rate=16000, min_silence_duration_ms=800)
    assert detector.model is not None
    assert detector.iterator is not None

    # Test reset
    detector.reset()
    mock_iterator.reset_states.assert_called_once()

    # Test chunk processing
    chunk = np.zeros(512, dtype=np.float32)
    mock_iterator.return_value = {"start": 0}
    res = detector.process_chunk(chunk)
    assert res == {"start": 0}

@patch("speech.listen.pyaudio")
@patch("speech.listen.speak")
def test_listen_pyaudio_open_fails(mock_speak, mock_pyaudio):
    mock_p_inst = MagicMock()
    mock_pyaudio.PyAudio.return_value = mock_p_inst
    mock_p_inst.open.side_effect = Exception("Device busy")
    
    from speech.listen import listen
    res = listen()
    assert res == ""
    mock_speak.assert_called_once_with("Microphone connection failed. Please check your audio settings or permissions.")

@patch("speech.listen.pyaudio")
@patch("speech.listen.speak")
@patch("speech.listen.SileroVADDetector")
@patch("speech.listen.emit_event")
def test_listen_muted_mic_feedback(mock_emit, mock_vad, mock_speak, mock_pyaudio):
    mock_p_inst = MagicMock()
    mock_pyaudio.PyAudio.return_value = mock_p_inst
    mock_stream = MagicMock()
    mock_p_inst.open.return_value = mock_stream
    
    # Read returns silent data (0)
    mock_stream.read.return_value = b"\x00" * 1024
    
    # VAD detector doesn't see speech
    mock_vad_inst = MagicMock()
    mock_vad.return_value = mock_vad_inst
    mock_vad_inst.process_chunk.return_value = None
    
    from speech.listen import _record_and_transcribe
    # Set timeout=0.1 to return quickly
    res = _record_and_transcribe(timeout=0.1, phrase_time_limit=1, min_silence_ms=100)
    assert res == ""
    # Since amplitude is 0.0 < 0.001, it should say the microphone is muted
    mock_speak.assert_called_once_with("I didn't hear any audio. Is your microphone muted?")
