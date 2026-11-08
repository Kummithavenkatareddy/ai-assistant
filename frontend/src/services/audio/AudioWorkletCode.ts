/**
 * In-line AudioWorkletProcessor script for high-efficiency microphone capture and 16kHz resampling.
 * Slices audio into exact 80ms (1280-sample) PCM16 frames.
 */

export const WORKLET_PROCESSOR_NAME = "sam-audio-capture-processor";

export const AUDIO_WORKLET_CODE = `
class SamAudioCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetSampleRate = 16000;
    this.chunkSize = 1280; // 80ms @ 16kHz
    this.resampleRatio = 1.0;
    this.inputBuffer = [];
    this.outputBuffer = new Int16Array(this.chunkSize);
    this.outputIndex = 0;
    this.samplePosition = 0;

    this.port.onmessage = (event) => {
      if (event.data && event.data.type === 'configure') {
        const inputRate = event.data.sampleRate || sampleRate;
        this.resampleRatio = inputRate / this.targetSampleRate;
      }
    };
  }

  process(inputs, outputs, parameters) {
    const input = inputs[0];
    if (!input || !input[0] || input[0].length === 0) {
      return true;
    }

    const channelData = input[0];
    const inLen = channelData.length;
    const ratio = sampleRate / this.targetSampleRate;

    // Linear interpolation resampling to 16kHz
    let pos = this.samplePosition;
    while (pos < inLen - 1) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const s0 = channelData[idx];
      const s1 = channelData[idx + 1];
      const sample = s0 + frac * (s1 - s0);

      // Clamp and convert to PCM16
      const clamped = Math.max(-1.0, Math.min(1.0, sample));
      const s16 = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
      this.outputBuffer[this.outputIndex++] = s16;

      if (this.outputIndex >= this.chunkSize) {
        // Compute RMS and peak
        let sumSq = 0;
        let peak = 0;
        for (let i = 0; i < this.chunkSize; i++) {
          const val = this.outputBuffer[i] / 32768.0;
          sumSq += val * val;
          const absVal = Math.abs(val);
          if (absVal > peak) peak = absVal;
        }
        const rms = Math.sqrt(sumSq / this.chunkSize);

        // Copy buffer and dispatch
        const frameCopy = new Int16Array(this.outputBuffer);
        this.port.postMessage(
          {
            type: 'audio-frame',
            pcm: frameCopy.buffer,
            rms: rms,
            peak: peak,
          },
          [frameCopy.buffer]
        );

        this.outputIndex = 0;
      }

      pos += ratio;
    }

    this.samplePosition = pos - (inLen - 1);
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

