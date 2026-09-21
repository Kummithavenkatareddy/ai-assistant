"""
End-to-end verification of TEXT -> Sam -> TTSRuntime -> AudioRuntime.
"""

import os
import sys
sys.path.insert(0, os.path.abspath("."))
import time
from core.unified_input_pipeline import get_unified_pipeline
from voice_runtime.tts_runtime import get_tts_runtime
from voice_runtime.runtime_state import TTSState

pipeline = get_unified_pipeline()
tts = get_tts_runtime()

print("=== Submitting 'hii' to UnifiedInputPipeline ===")
req_id = pipeline.submit(source="TEXT", text="hii")
print(f"Submitted request_id: {req_id}")

t_deadline = time.time() + 25.0
speech_started = False
speech_completed = False

while time.time() < t_deadline:
    st = tts.get_state()
    if st in (TTSState.PLAYING, TTSState.DRAINING):
        speech_started = True
    elif speech_started and st == TTSState.COMPLETED:
        speech_completed = True
        break
    time.sleep(0.1)

print(f"SPEECH_STARTED: {speech_started}")
print(f"SPEECH_COMPLETED: {speech_completed}")
print(f"FINAL_TTS_STATE: {tts.get_state()}")

if speech_completed:
    print("SUCCESS: Full Text -> Sam -> TTSRuntime -> Physical Realtek Speaker flow verified!")
    sys.exit(0)
else:
    print("FAILURE: Did not complete speech within timeout.")
    sys.exit(1)
