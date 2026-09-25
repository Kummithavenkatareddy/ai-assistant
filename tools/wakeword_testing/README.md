# Isolated Wake-Word Testing Harness (`hey_sam.onnx`)

A standalone, completely isolated testing and evaluation environment for validating the custom neural wake-word model (`hey_sam.onnx`) on Windows before integrating it into Sam's production voice architecture.

---

## 1. Purpose

This test tool provides a direct, minimal pipeline:

$$\text{MICROPHONE} \longrightarrow \text{16 kHz Mono PCM} \longrightarrow \text{AudioFeatures (Mel + Embed)} \longrightarrow \text{hey\_sam.onnx} \longrightarrow \text{Raw Score} \longrightarrow \text{Terminal / CSV}$$

It allows you to:
- Test live streaming microphone sensitivity and score distribution in real-time.
- Record local audio clips for positive phrases ("hey sam") and negative phrases ("hey son", "hey same", background speech, silence).
- Evaluate WAV audio clips reproducibly across experimental thresholds.
- Aggregate metrics and evaluate true detections vs. false activations.

---

## 2. Isolation Guarantee

This testing harness operates with **100% architectural isolation**:
- **Zero Production Imports**: Does not import `VoiceSessionManager`, `UnifiedInputPipeline`, `ai.gateway`, `speech.speak`, `speech.listen`, `wakeword.supervisor`, `core.*`, `services.*`, or any FastAPI/WebSocket/LLM systems.
- **No Side-Effects**: It cannot invoke LLMs (Gemini, OpenRouter, Qwen), cannot trigger TTS (Kokoro, pyttsx3), cannot execute OS automation, and cannot send messages.
- **Zero Production File Changes**: Does not edit, overwrite, or mutate any production configuration (`config/settings.json`, `config/settings.py`) or model files.
- **No Git Leaks**: Audio recordings (`recordings/*.wav`) and CSV logs (`results/*.csv`) are ignored by Git.

---

## 3. Model Location

The model under test is:
```text
models/wakeword/hey_sam.onnx
```

- **Format**: ONNX model trained for openWakeWord.
- **Expected Input**: Tensor `onnx::Flatten_0` of shape `[1, 16, 96]` float32 (16 frames of 96-dimensional acoustic embeddings).
- **Expected Output**: Tensor `39` of shape `[1, 1]` float32 (sigmoid probability score between `0.0` and `1.0`).
- **Feature Extraction**: Automatically routed through openWakeWord's official preprocessor pipeline (`melspectrogram.onnx` and `embedding_model.onnx`).
- **Companion TFLite File**: `models/wakeword/hey_sam.tflite` is detected on disk, but is intentionally kept separate and does not participate in this ONNX test.

---

## 4. Installation & Environment

This harness uses the existing virtual environment in the project (`agent` venv) and requires no new packages to be installed globally.

### Recommended Environment (Project Virtual Environment):
```powershell
# From the repository root:
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --list-devices
```

### Alternatively, using an activated shell:
```powershell
cd tools\wakeword_testing
..\..\agent\Scripts\Activate.ps1
python run_test.py --list-devices
```

### Standalone Requirements (If setting up a separate venv):
```powershell
pip install -r tools\wakeword_testing\requirements.txt
```

---

## 5. Device Listing

To inspect all available Windows audio input devices, host APIs, native sample rates, and channel counts:

```powershell
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --list-devices
```

Example Output:
```text
=================================================================
AVAILABLE AUDIO INPUT DEVICES
=================================================================
  Index  0: Microsoft Sound Mapper - Input
            Host API: MME | Channels: 2 | Native Rate: 44100 Hz
  Index  1: Microphone Array (Intel® Smart  [SYSTEM DEFAULT]
            Host API: MME | Channels: 2 | Native Rate: 44100 Hz
  Index  4: Primary Sound Capture Driver
            Host API: Windows DirectSound | Channels: 2 | Native Rate: 44100 Hz
  Index  5: Microphone Array (Intel® Smart Sound Technology for Digital Microphones)
            Host API: Windows DirectSound | Channels: 2 | Native Rate: 44100 Hz
  Index  9: Microphone Array (Intel® Smart Sound Technology for Digital Microphones)
            Host API: Windows WASAPI | Channels: 2 | Native Rate: 48000 Hz
=================================================================
```

---

## 6. Live Testing (Primary Mode)

Start live continuous scoring using the default microphone:

```powershell
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py
```

### Selecting an Explicit Microphone:
Use the `--device` option with the index from the device listing:
```powershell
# Test via Windows WASAPI Microphone Array (Index 9)
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --device 9

# Test via MME Microphone Array (Index 1)
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --device 1
```

### Throttling Terminal Prints:
Prevent terminal flooding by adjusting `--display-interval` (default is 0.10s):
```powershell
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --display-interval 0.20
```

To stop live scoring at any time, press `Ctrl+C`.

---

## 7. Threshold Testing

Test candidate triggers at different sensitivity thresholds. When the model score meets or exceeds the threshold, the runner prints an `EXPERIMENTAL WAKE CANDIDATE` notice:

```powershell
# Test with default threshold (0.50)
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --threshold 0.50

# Test with conservative threshold (0.70)
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --threshold 0.70

# Test with aggressive threshold (0.35)
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --threshold 0.35
```

Live Output Example:
```text
[12:12:18] score=0.0000
[12:12:18] score=0.0010
[12:12:19] score=0.8124  <-- candidate

--------------------------------------------------
EXPERIMENTAL WAKE CANDIDATE
score=0.8124
timestamp=2026-09-25 12:12:19
--------------------------------------------------

[12:12:19] score=0.9241  <-- candidate
[12:12:20] score=0.0031
```

> **Note**: An `EXPERIMENTAL WAKE CANDIDATE` is solely a benchmark event for analysis. It does **not** fire any action or trigger Sam.

---

## 8. Recording Test Clips

Record audio clips directly to `tools/wakeword_testing/recordings/` strictly formatted as 16 kHz mono 16-bit PCM WAV:

```powershell
# Record a 3.0s positive sample
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --record --duration 3.0 --label "hey_sam"

# Record negative / confusable samples
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --record --duration 3.0 --label "hey_son"
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --record --duration 3.0 --label "hey_same"
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --record --duration 4.0 --label "background_speech"
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --record --duration 3.0 --label "silence"
```

Files are named with timestamps (e.g. `hey_sam_20260925_121326.wav`) and automatically saved in `recordings/`.

---

## 9. WAV Evaluation

Run local WAV files through the exact same inference pipeline as live streaming:

### Evaluating a Single WAV:
```powershell
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --evaluate --audio tools\wakeword_testing\recordings\hey_sam_01.wav --label "positive"
```

### Evaluating with a Custom Threshold:
```powershell
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --evaluate --audio tools\wakeword_testing\recordings\hey_son_01.wav --label "negative" --threshold 0.60
```

### Batch Evaluating All WAVs in Recordings Folder:
```powershell
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --evaluate
```

Evaluation output displays:
- Duration and chunk count
- Maximum score
- Mean score
- Minimum score
- Threshold crossings
- Classification status (`YES` / `NO`)

---

## 10. CSV Results

Every evaluation is automatically recorded to:
```text
tools/wakeword_testing/results/wakeword_results.csv
```

CSV Schema:
| Column | Description |
|---|---|
| `timestamp` | Date and time of evaluation |
| `label` | Test category (positive, negative, noise, etc.) |
| `audio_file` | Source WAV file name |
| `duration_sec` | Duration in seconds |
| `max_score` | Peak wake-word confidence score `[0.0, 1.0]` |
| `mean_score` | Average score across the audio clip |
| `threshold` | Threshold tested |
| `threshold_crossings` | How many separate times score crossed threshold |
| `detected` | `YES` if `max_score >= threshold`, else `NO` |

---

## 11. Evaluation Summary

Summarize all recorded test metrics and compare positive detections against false activations:

```powershell
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --summary
```

### Test Summary with a Different Hypothetical Threshold:
```powershell
.\agent\Scripts\python.exe tools\wakeword_testing\run_test.py --summary --threshold 0.65
```

Example Output:
```text
============================================================
Wake-word evaluation summary
============================================================
Results File:      C:\...\tools\wakeword_testing\results\wakeword_results.csv
Total Evaluated:   30
Positive samples:  15
Negative samples:  15
------------------------------------------------------------
Positive max-score:
  min:  0.7241
  mean: 0.8850
  max:  0.9632

Negative max-score:
  min:  0.0001
  mean: 0.0421
  max:  0.3120
------------------------------------------------------------
Evaluation Threshold: 0.50
Positive detections:  15 / 15 (100.0%)
False detections:     0 / 15 (0.0%)
------------------------------------------------------------
IMPORTANT NOTE:
  Do not call this 'accuracy' unless the dataset and labeling
  justify that terminology. A reliable threshold requires diverse
  acoustic conditions, multiple speakers, and negative samples.
============================================================
```

---

## 12. Troubleshooting

1. **`PortAudio Error: -9997 Invalid sample rate`**:
   - Some Windows WASAPI microphones only open at native sample rates (e.g. 48,000 Hz) and 2 channels.
   - The test tool automatically handles this by opening at native hardware rates and software-resampling to 16 kHz mono.
   - If a specific device fails, specify `--device 1` (MME device) or `--device 0` (System Mapper).

2. **`Missing Feature Models (melspectrogram.onnx / embedding_model.onnx)`**:
   - Custom wake-word models require openWakeWord's acoustic feature extractor models.
   - The tool automatically looks for cached resource models in `agent\Lib\site-packages\openwakeword\resources\models`.
   - Always run the script with `.\agent\Scripts\python.exe`.

3. **Background Noise or Low Scores**:
   - Check Windows Microphone volume / boost in Windows Settings > Sound > Input.
   - Ensure the microphone is placed 0.3m to 1.5m away.

---

## 13. How to Interpret Scores

| Score Range | Significance | Action / Meaning |
|---|---|---|
| `0.000 - 0.100` | Silence / Ambient Noise / Normal Speech | Clear rejection. Model does not hear "Hey Sam". |
| `0.100 - 0.400` | Phonetic similarity ("Hey son", "Hey same") | Partial phonetic match, but below activation target. |
| `0.400 - 0.650` | Soft utterance, distance, or boundary case | Potential wake candidate; may require threshold tuning. |
| `0.650 - 1.000` | Strong, confident wake detection | Clear "Hey Sam" utterance. |

---

## 14. Why Threshold Should NOT Be Chosen From One Sample

A single sample spoken by one person in a quiet room does **not** reflect real-world performance:
1. **Acoustic Variance**: Room reverberation, distance from microphone, fan noise, and background chatter alter spectral embeddings.
2. **Vocal Variations**: Pitch changes, speaking rate, whispering, morning voice, and vocal fatigue affect phonetic alignment.
3. **False Positive Exposure**: Over 8 hours of desktop use, an overly sensitive threshold (e.g. `0.35`) may trigger dozens of times on casual speech or YouTube videos.
4. **Validation Methodology**: Test at least:
   - 20-30 positive samples across different volumes and distances.
   - 50+ negative samples (confusables like "Hey son", "Hey Sean", "Same", general conversation, TV speech, keyboard clicks).
   - Choose the threshold that maximizes True Positives while keeping False Positives near 0.

---

## 15. Next Step: Speaker-Verifier Training

Once `hey_sam.onnx` achieves a clean separation on the target wake phrase:
1. **Speaker Verification Layer**: Train an acoustic speaker embedding verifier (e.g. speechbrain ECAPA-TDNN / openWakeWord verifier) on your specific voice (`hey_sam_speaker.pkl`).
2. **Two-Stage Gate**:
   - Stage 1: `hey_sam.onnx` detects wake phrase (open to anyone saying "Hey Sam").
   - Stage 2: Speaker verifier confirms that *you* said it, rejecting unauthorized voices.
3. **Production Integration**: Only after both stages are benchmarked offline should models be configured in Sam's `settings.json`.
