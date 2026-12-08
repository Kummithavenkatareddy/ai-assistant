/**
 * Audio Transport Protocol for SAM.
 * 
 * Defines binary framing for:
 * - SAM1: Client -> Backend Audio Input (16kHz mono PCM16)
 * - SAM2: Backend -> Client Audio Output / TTS chunks
 */

export const SAM1_MAGIC = 0x53414d31; // "SAM1" in ASCII (Big-Endian)
export const SAM2_MAGIC = 0x53414d32; // "SAM2" in ASCII (Big-Endian)

export const PROTOCOL_VERSION = 1;

export enum AudioEncoding {
  PCM_S16LE = 1,
  PCM_F32LE = 2,
}

export interface AudioInputHeader {
  magic: number;
  version: number;
  encoding: AudioEncoding;
  channels: number;
  flags: number;
  sampleRate: number;
  samplesPerFrame: number;
  reserved: number;
  sequence: number;
  timestamp: number;
  sessionIdHash: number;
}

export interface AudioInputPacket {
  header: AudioInputHeader;
  pcm16: Int16Array;
}

export interface AudioOutputHeader {
  magic: number;
  version: number;
  encoding: AudioEncoding;
  channels: number;
  isLastChunk: boolean;
  sampleRate: number;
  chunkIndex: number;
  sampleCount: number;
  timestamp: number;
  requestIdHash: number;
}

export interface AudioOutputPacket {
  header: AudioOutputHeader;
  pcm: Int16Array | Float32Array;
}

/**
 * Simple string hash to uint32 for session/request tracking.
 */
export function hashStringToUint32(str: string): number {
  let hash = 5381;
  for (let i = 0; i < str.length; i++) {
    hash = ((hash << 5) + hash) + str.charCodeAt(i);
    hash |= 0;
  }
  return hash >>> 0;
}

/**
 * Packs a 1280-sample 16kHz mono Int16 PCM frame into a binary SAM1 WebSocket packet.
 * Total size = 32-byte header + 2560-byte payload = 2592 bytes.
 */
export function packAudioInputFrame(
  pcm16: Int16Array,
  sequence: number,
  timestampSeconds: number,
  sessionId: string = "",
  muted: boolean = false
): ArrayBuffer {
  const HEADER_SIZE = 32;
  const PAYLOAD_SIZE = pcm16.byteLength;
  const buffer = new ArrayBuffer(HEADER_SIZE + PAYLOAD_SIZE);
  const view = new DataView(buffer);

  // Magic "SAM1" (0x53, 0x41, 0x4D, 0x31)
  view.setUint32(0, SAM1_MAGIC, false);
  view.setUint8(4, PROTOCOL_VERSION);
  view.setUint8(5, AudioEncoding.PCM_S16LE);
  view.setUint8(6, 1); // 1 channel
  view.setUint8(7, muted ? 1 : 0);
  view.setUint32(8, 16000, false); // 16 kHz
  view.setUint16(12, pcm16.length, false); // 1280 samples
  view.setUint16(14, 0, false); // reserved
  view.setUint32(16, sequence, false);
  view.setFloat64(20, timestampSeconds, false);
  view.setUint32(28, hashStringToUint32(sessionId), false);

  // Copy PCM samples
  new Int16Array(buffer, HEADER_SIZE).set(pcm16);
  return buffer;
}

/**
 * Unpacks a binary SAM1 WebSocket packet.
 */
export function unpackAudioInputFrame(buffer: ArrayBuffer): AudioInputPacket | null {
  if (buffer.byteLength < 32) return null;
  const view = new DataView(buffer);
  const magic = view.getUint32(0, false);
  if (magic !== SAM1_MAGIC) return null;

  const version = view.getUint8(4);
  const encoding = view.getUint8(5);
  const channels = view.getUint8(6);
  const flags = view.getUint8(7);
  const sampleRate = view.getUint32(8, false);
  const samplesPerFrame = view.getUint16(12, false);
  const reserved = view.getUint16(14, false);
  const sequence = view.getUint32(16, false);
  const timestamp = view.getFloat64(20, false);
  const sessionIdHash = view.getUint32(28, false);

  const pcmBytes = buffer.byteLength - 32;
  const expectedBytes = samplesPerFrame * 2;
  if (pcmBytes < expectedBytes) return null;

  const pcm16 = new Int16Array(buffer.slice(32, 32 + expectedBytes));

  return {
    header: {
      magic,
      version,
      encoding,
      channels,
      flags,
      sampleRate,
      samplesPerFrame,
      reserved,
      sequence,
      timestamp,
      sessionIdHash,
    },
    pcm16,
  };
}

/**
 * Packs a binary SAM2 WebSocket packet (Backend -> Frontend TTS chunk).
 */
export function packAudioOutputChunk(
  pcm: Int16Array,
  sampleRate: number,
  chunkIndex: number,
  isLastChunk: boolean,
  timestamp: number = Date.now() / 1000,
  requestId: string = ""
): ArrayBuffer {
  const headerSize = 32;
  const payloadBytes = pcm.byteLength;
  const buffer = new ArrayBuffer(headerSize + payloadBytes);
  const view = new DataView(buffer);

  view.setUint32(0, SAM2_MAGIC, false);
  view.setUint8(4, PROTOCOL_VERSION);
  view.setUint8(5, AudioEncoding.PCM_S16LE);
  view.setUint8(6, 1); // mono
  view.setUint8(7, isLastChunk ? 1 : 0);
  view.setUint32(8, sampleRate, false);
  view.setUint32(12, chunkIndex, false);
  view.setUint32(16, pcm.length, false);
  view.setFloat64(20, timestamp, false);
  view.setUint32(28, hashStringToUint32(requestId), false);

  const payloadView = new Int16Array(buffer, headerSize);
  payloadView.set(pcm);

  return buffer;
}

/**
 * Unpacks a binary SAM2 WebSocket packet (Backend -> Frontend TTS chunk).
 */
export function unpackAudioOutputChunk(buffer: ArrayBuffer): AudioOutputPacket | null {
  if (buffer.byteLength < 32) return null;
  const view = new DataView(buffer);
  const magic = view.getUint32(0, false);
  if (magic !== SAM2_MAGIC) return null;

  const version = view.getUint8(4);
  const encoding = view.getUint8(5);
  const channels = view.getUint8(6);
  const isLastChunk = view.getUint8(7) === 1;
  const sampleRate = view.getUint32(8, false);
  const chunkIndex = view.getUint32(12, false);
  const sampleCount = view.getUint32(16, false);
  const timestamp = view.getFloat64(20, false);
  const requestIdHash = view.getUint32(28, false);

  const payloadBuffer = buffer.slice(32);
  let pcm: Int16Array | Float32Array;

  if (encoding === AudioEncoding.PCM_S16LE) {
    pcm = new Int16Array(payloadBuffer);
  } else {
    pcm = new Float32Array(payloadBuffer);
  }

  return {
    header: {
      magic,
      version,
      encoding,
      channels,
      isLastChunk,
      sampleRate,
      chunkIndex,
      sampleCount,
      timestamp,
      requestIdHash,
    },
    pcm,
  };
}

