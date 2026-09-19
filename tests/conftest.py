import pytest
from speech.audio_lock import release_microphone_lock

@pytest.fixture(autouse=True)
def clean_audio_lock():
    yield
    release_microphone_lock()
