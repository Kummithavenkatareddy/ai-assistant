/**
 * In-line AudioWorkletProcessor script for high-efficiency microphone capture and 16kHz resampling.
 * Slices audio into exact 80ms (1280-sample) mono PCM16 frames and computes privacy-safe signal stats.
 */

export const WORKLET_PROCESSOR_NAME = "sam-audio-capture-processor";

export const AUDIO_WORKLET_CODE = `
class SamAudioCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetSampleRate = 16000;
    this.chunkSize = 1280; // 80ms @ 16kHz
    this.inputRate = sampleRate || 48000;
    this.outputBuffer = new Int16Array(this.chunkSize);
    this.outputIndex = 0;
    this.samplePosition = 0;
    this.lastSample = 0;
    this.hasLastSample = false;

    this.rawSumSq = 0;
    this.rawPeak = 0;
    this.rawNonzero = 0;
    this.rawCount = 0;

    this.port.onmessage = (event) => {
      if (event.data && event.data.type === 'configure') {
        if (event.data.sampleRate) {
          this.inputRate = event.data.sampleRate;
        }
      }
    };
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0] || input[0].length === 0) {
      return true;
    }

    const chCount = input.length;
    const inLen = input[0].length;
    const sr = this.inputRate || sampleRate || 48000;
    const ratio = sr / this.targetSampleRate;

    // Average multi-channel capture into mono Float32 buffer
    const mono = new Float32Array(inLen);
    if (chCount === 1) {
      mono.set(input[0]);
    } else {
      for (let i = 0; i < inLen; i++) {
        let sum = 0;
        for (let c = 0; c < chCount; c++) {
          sum += input[c][i] || 0;
        }
        mono[i] = sum / chCount;
      }
    }

    // Track Stage 1 raw capture stats before resampling
    for (let i = 0; i < inLen; i++) {
      const s = mono[i];
      this.rawSumSq += s * s;
      const absS = Math.abs(s);
      if (absS > this.rawPeak) this.rawPeak = absS;
      if (absS > 1e-6) this.rawNonzero++;
      this.rawCount++;
    }

    // Continuous fractional linear interpolation with previous-block carryover
    let pos = this.samplePosition;
    while (pos < inLen) {
      let sample = 0;
      if (pos < 0 && this.hasLastSample) {
        const frac = pos + 1.0;
        sample = this.lastSample + frac * (mono[0] - this.lastSample);
      } else {
        const idx = Math.max(0, Math.floor(pos));
        if (idx >= inLen - 1) {
          break;
        }
        const frac = pos - idx;
        const s0 = mono[idx];
        const s1 = mono[idx + 1];
        sample = s0 + frac * (s1 - s0);
      }

      const clamped = Math.max(-1.0, Math.min(1.0, sample));
      const s16 = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
      this.outputBuffer[this.outputIndex++] = s16;

      if (this.outputIndex >= this.chunkSize) {
        let sumSq = 0;
        let peak = 0;
        let nonzero = 0;
        let clipped = 0;
        for (let i = 0; i < this.chunkSize; i++) {
          const i16 = this.outputBuffer[i];
          if (i16 !== 0) nonzero++;
          if (i16 >= 32767 || i16 <= -32768) clipped++;
          const val = i16 / 32768.0;
          sumSq += val * val;
          const absVal = Math.abs(val);
          if (absVal > peak) peak = absVal;
        }
        const rms = Math.sqrt(sumSq / this.chunkSize);
        const rawRms = this.rawCount > 0 ? Math.sqrt(this.rawSumSq / this.rawCount) : 0;
        const rawNonzeroRatio = this.rawCount > 0 ? this.rawNonzero / this.rawCount : 0;

        const frameCopy = new Int16Array(this.outputBuffer);
        this.port.postMessage(
          {
            type: 'audio-frame',
            pcm: frameCopy.buffer,
            rms: rms,
            peak: peak,
            nonzeroRatio: nonzero / this.chunkSize,
            clippingRatio: clipped / this.chunkSize,
            sampleCount: this.chunkSize,
            sampleRate: this.targetSampleRate,
            rawRms: rawRms,
            rawPeak: this.rawPeak,
            rawNonzeroRatio: rawNonzeroRatio,
            rawSampleRate: sr,
            rawChannels: chCount,
          },
          [frameCopy.buffer]
        );

        this.outputIndex = 0;
        this.rawSumSq = 0;
        this.rawPeak = 0;
        this.rawNonzero = 0;
        this.rawCount = 0;
      }

      pos += ratio;
    }

    this.lastSample = mono[inLen - 1];
    this.hasLastSample = true;
    this.samplePosition = pos - inLen;
    return true;
  }
}

registerProcessor('${WORKLET_PROCESSOR_NAME}', SamAudioCaptureProcessor);
`;

/**
 * Creates an object URL for the AudioWorklet script.
 */
export function createAudioWorkletUrl(): string {
  const blob = new Blob([AUDIO_WORKLET_CODE], { type: "application/javascript" });
  return URL.createObjectURL(blob);
}
