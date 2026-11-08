import { describe, it, expect } from "vitest";
import {
  packAudioInputFrame,
  unpackAudioInputFrame,
  packAudioOutputChunk,
  unpackAudioOutputChunk,
  hashStringToUint32,
  SAM1_MAGIC,
  SAM2_MAGIC,
  AudioEncoding,
} from "../audioProtocol";

describe("audioProtocol", () => {
  it("packs and unpacks valid SAM1 audio input frame", () => {
    const samplesCount = 1280;
    const pcm16 = new Int16Array(samplesCount);
    for (let i = 0; i < samplesCount; i++) {
      pcm16[i] = (i * 25) % 32767;
    }

    const seq = 42;
    const ts = 1710000000.5;
    const sessId = "test-session-123";

    const buffer = packAudioInputFrame(pcm16, seq, ts, sessId, false);
    expect(buffer.byteLength).toBe(32 + samplesCount * 2);

    const unpacked = unpackAudioInputFrame(buffer);
    expect(unpacked).not.toBeNull();
    if (!unpacked) return;

    expect(unpacked.header.magic).toBe(SAM1_MAGIC);
    expect(unpacked.header.version).toBe(1);
    expect(unpacked.header.encoding).toBe(AudioEncoding.PCM_S16LE);
    expect(unpacked.header.channels).toBe(1);
    expect(unpacked.header.flags).toBe(0);
    expect(unpacked.header.sampleRate).toBe(16000);
    expect(unpacked.header.samplesPerFrame).toBe(1280);
    expect(unpacked.header.sequence).toBe(42);
    expect(unpacked.header.timestamp).toBeCloseTo(ts, 4);
    expect(unpacked.header.sessionIdHash).toBe(hashStringToUint32(sessId));

    expect(unpacked.pcm16.length).toBe(samplesCount);
    expect(unpacked.pcm16[0]).toBe(pcm16[0]);
    expect(unpacked.pcm16[100]).toBe(pcm16[100]);
  });

  it("rejects invalid magic or truncated SAM1 frame", () => {
    const invalidBuffer = new ArrayBuffer(20);
    expect(unpackAudioInputFrame(invalidBuffer)).toBeNull();

    const badMagicBuffer = new ArrayBuffer(2592);
    new DataView(badMagicBuffer).setUint32(0, 0x12345678);
    expect(unpackAudioInputFrame(badMagicBuffer)).toBeNull();
  });

  it("packs and unpacks SAM2 audio output chunk", () => {
    const sampleCount = 2400;
    const pcm = new Int16Array(sampleCount);
    for (let i = 0; i < sampleCount; i++) pcm[i] = 1000 + i;

    const buffer = packAudioOutputChunk(
      pcm,
      24000,
      3,
      true,
      1710000001.0,
      "req-abc"
    );

    const unpacked = unpackAudioOutputChunk(buffer);
    expect(unpacked).not.toBeNull();
    if (!unpacked) return;

    expect(unpacked.header.magic).toBe(SAM2_MAGIC);
    expect(unpacked.header.isLastChunk).toBe(true);
    expect(unpacked.header.sampleRate).toBe(24000);
    expect(unpacked.header.chunkIndex).toBe(3);
    expect(unpacked.header.sampleCount).toBe(sampleCount);
    expect(unpacked.header.requestIdHash).toBe(hashStringToUint32("req-abc"));
    expect(unpacked.pcm.length).toBe(sampleCount);
    expect(unpacked.pcm[0]).toBe(1000);
  });
});

