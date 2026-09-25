# Sam Personalized Wake Word Training & Tooling Guide

This directory contains standalone tools and configurations for training and verifying Sam's two-stage personalized wake-word system:
1. **Stage 1**: Custom openWakeWord base ONNX model (`hey_sam.onnx`) detecting the wake phrase.
2. **Stage 2**: Speaker-specific verifier (`hey_sam_speaker.pkl`) validating enrolled voice acoustics.

---

## 1. Required Audio Specifications

All training and evaluation audio MUST adhere to the following format:
- **Container**: WAV
- **Sample Rate**: 16,000 Hz (16 kHz)
- **Channels**: 1 (Mono)
- **Bit Depth**: 16-bit Signed Integer PCM
- **Duration**: ~1.5 to 2.5 seconds per clip

---

## 2. Directory Structure

```
tools/wakeword_training/
├── positive/          # Enrolled user saying "Hey Sam" (30+ clips recommended)
├── negative/          # Enrolled user saying non-wake phrases (30+ clips)
├── background/        # Ambient room noise, typing, music, fan hum
├── validation/        # Test clips for false-positive & latency testing
├── scripts/
│   ├── record_samples.py      # Interactive microphone recording utility
│   ├── train_verifier.py      # Official OpenWakeWord speaker verifier trainer
│   └── evaluate_wakeword.py   # Accuracy, false-activation, and latency benchmark
├── config/
│   └── hey_sam.yml            # Base openWakeWord model synthetic training config
└── README.md
```

---

## 3. Recording Training Samples

Use the standalone recorder to collect training samples. It does not require Sam to be running:

### A. Positive Samples ("Hey Sam")
Record at least 30 samples of your voice saying "Hey Sam" with varying inflections, distances (near-field 0.5m, far-field 2m), and vocal energy:
```bash
python tools/wakeword_training/scripts/record_samples.py --mode positive --count 30
```

### B. Negative Samples (General Speech)
Record at least 30 samples of your voice speaking sentences, conversational words, or similar-sounding names (*"Hey Dan"*, *"Sam is here"*, *"Open chrome"*), but **NEVER** saying the exact wake phrase:
```bash
python tools/wakeword_training/scripts/record_samples.py --mode negative --count 30
```

### C. Background Noise Samples
Record 5-10 clips of silence, mechanical keyboard typing, laptop fans, or background music:
```bash
python tools/wakeword_training/scripts/record_samples.py --mode background --count 10
```

---

## 4. How to Train the Base OpenWakeWord Model (`hey_sam.onnx`)

The base model detects the words *"Hey Sam"* across any speaker using synthetic data augmentation.

1. Follow the official openWakeWord training notebook / repository:
   [https://github.com/dscripka/openWakeWord](https://github.com/dscripka/openWakeWord)
2. Use the provided configuration:
   [`tools/wakeword_training/config/hey_sam.yml`](file:///c:/Users/kvred/projects/ai-assistant/tools/wakeword_training/config/hey_sam.yml)
3. The training pipeline:
   - Generates ~15,000 synthetic TTS clips using Piper voices saying *"hey sam"*.
   - Applies room impulse responses (RIRs) and background noise augmentation.
   - Trains an ONNX classification model on openWakeWord Audio Spectrogram Transformer (AST) 96-dim embeddings.
4. Export the resulting ONNX model as:
   `hey_sam.onnx`

---

## 5. How to Train the Speaker Verifier (`hey_sam_speaker.pkl`)

Once you have `hey_sam.onnx` and your recorded samples in `positive/` and `negative/`:

Run the official training script:
```bash
python tools/wakeword_training/scripts/train_verifier.py \
    --model models/wakeword/hey_sam.onnx \
    --positive-dir tools/wakeword_training/positive \
    --negative-dir tools/wakeword_training/negative \
    --output models/wakeword/hey_sam_speaker.pkl
```

The script will:
1. Validate every WAV file (ensuring 16kHz mono 16-bit PCM).
2. Extract openWakeWord embedding features for positive and negative clips.
3. Fit a Scikit-Learn Logistic Regression pipeline with feature scaling.
4. Save the trained verifier artifact to `models/wakeword/hey_sam_speaker.pkl`.

---

## 6. How to Evaluate the Model

Evaluate true wake detections, false alarms, and verification latencies:
```bash
python tools/wakeword_training/scripts/evaluate_wakeword.py \
    --model models/wakeword/hey_sam.onnx \
    --verifier models/wakeword/hey_sam_speaker.pkl \
    --test-dir tools/wakeword_training/validation \
    --wake-threshold 0.5 \
    --verifier-threshold 0.5
```

The evaluator benchmarks:
- **True positive rate**: Your voice saying *"Hey Sam"* triggers wake.
- **Impostor rejection**: Other voices saying *"Hey Sam"* are discarded by the verifier.
- **Acoustic false alarms**: Similar phrases (*"Hey Pam"*, *"Sam"*) remain passive.
- **Latency**: Verification overhead (< 15 ms).

---

## 7. Installing Artifacts in Production

Place the generated artifacts into the standard model directory:
```
models/wakeword/
├── hey_sam.onnx
└── hey_sam_speaker.pkl
```

Configure Sam in `.env` or `config/settings.json`:
```env
SAM_WAKEWORD_MODE=auto
SAM_WAKEWORD_MODEL_PATH=models/wakeword/hey_sam.onnx
SAM_WAKEWORD_VERIFIER_PATH=models/wakeword/hey_sam_speaker.pkl
SAM_WAKEWORD_THRESHOLD=0.50
SAM_WAKEWORD_VERIFIER_THRESHOLD=0.50
```

---

## 8. Rollback to Fallback Mode

If the custom model is ever removed, corrupted, or you wish to revert to the VAD-gated Faster-Whisper keyword fallback:

Set in `.env`:
```env
SAM_WAKEWORD_MODE=fallback
```
Or when `SAM_WAKEWORD_MODE=auto` and either artifact is missing, Sam **automatically and safely falls back** to the Faster-Whisper keyword fallback without crashing.
