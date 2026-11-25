import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { AudioPlaybackManager } from "../AudioPlaybackManager";
import { webSocketService } from "../../websocketService";
import { SAM2_MAGIC, AudioEncoding, hashStringToUint32 } from "../audioProtocol";

describe("AudioPlaybackManager", () => {
  let manager: AudioPlaybackManager;
  let mockSourceNode: any;
  let mockContext: any;

  beforeEach(() => {
    vi.restoreAllMocks();

    mockSourceNode = {
      buffer: null,
      connect: vi.fn(),
      disconnect: vi.fn(),
      start: vi.fn(),
      stop: vi.fn(),
      onended: null,
    };

    mockContext = {
      state: "running",
      currentTime: 10.0,
      createBuffer: vi.fn().mockReturnValue({
        duration: 0.1,
        getChannelData: vi.fn().mockReturnValue(new Float32Array(2400)),
      }),
      createBufferSource: vi.fn().mockReturnValue(mockSourceNode),
      createAnalyser: vi.fn().mockReturnValue({
        fftSize: 256,
        smoothingTimeConstant: 0.25,
        connect: vi.fn(),
        disconnect: vi.fn(),
        getByteTimeDomainData: vi.fn(),
      }),
      createGain: vi.fn().mockReturnValue({
        gain: { value: 1.0 },
        connect: vi.fn(),
      }),
      destination: {},
      resume: vi.fn().mockResolvedValue(undefined),
      close: vi.fn().mockResolvedValue(undefined),
    };

    (global as any).AudioContext = vi.fn().mockImplementation(function (this: any) {
      return mockContext;
    });
    (global as any).window = {
      AudioContext: (global as any).AudioContext,
    };

    manager = AudioPlaybackManager.getInstance();
  });

  afterEach(() => {
    manager.cleanup();
  });

  it("starts in IDLE state", () => {
    expect(manager.getState()).toBe("IDLE");
    expect(manager.isSpeaking()).toBe(false);
  });

  it("transitions to BUFFERING on onTtsStart", () => {
    manager.onTtsStart("req-123", 24000, 1);
    expect(manager.getState()).toBe("BUFFERING");
    expect(manager.getActiveRequestId()).toBe("req-123");
  });

  it("plays binary SAM2 chunk and notifies WebSocket", () => {
    const wsSpy = vi.spyOn(webSocketService, "sendMessage").mockReturnValue(true);

    manager.onTtsStart("req-456", 24000, 1);

    // Create a 2400-sample SAM2 packet
    const pcm = new Int16Array(2400);
    const headerSize = 32;
    const buffer = new ArrayBuffer(headerSize + pcm.byteLength);
    const view = new DataView(buffer);
    view.setUint32(0, SAM2_MAGIC, false);
    view.setUint8(4, 1);
    view.setUint8(5, AudioEncoding.PCM_S16LE);
    view.setUint8(6, 1);
    view.setUint8(7, 0); // not last
    view.setUint32(8, 24000, false);
    view.setUint32(12, 0, false);
    view.setUint32(16, 2400, false);
    view.setFloat64(20, 100.0, false);
    view.setUint32(28, 999, false);

    manager.handleBinaryChunk(buffer);

    expect(manager.getState()).toBe("PLAYING");
    expect(mockSourceNode.start).toHaveBeenCalled();
    expect(wsSpy).toHaveBeenCalledWith({
      type: "PLAYBACK_STARTED",
      request_id: "req-456",
    });
  });

  it("aborts playback on user barge-in / stopPlayback and notifies WebSocket", () => {
    const wsSpy = vi.spyOn(webSocketService, "sendMessage").mockReturnValue(true);

    manager.onTtsStart("req-789", 24000, 1);
    manager.stopPlayback("INTERRUPTED");

    expect(manager.getState()).toBe("INTERRUPTED");
    expect(manager.isSpeaking()).toBe(false);
    expect(wsSpy).toHaveBeenCalledWith({
      type: "PLAYBACK_INTERRUPTED",
      request_id: "req-789",
    });
  });

  it("drops stale chunks after interruption so cancelled TTS cannot restart playback", () => {
    manager.onTtsStart("req-stale", 24000, 1);
    manager.stopPlayback("INTERRUPTED", "req-stale");

    const pcm = new Int16Array(2400);
    const buffer = new ArrayBuffer(32 + pcm.byteLength);
    const view = new DataView(buffer);
    view.setUint32(0, SAM2_MAGIC, false);
    view.setUint8(4, 1);
    view.setUint8(5, AudioEncoding.PCM_S16LE);
    view.setUint8(6, 1);
    view.setUint8(7, 1);
    view.setUint32(8, 24000, false);
    view.setUint32(12, 0, false);
    view.setUint32(16, 2400, false);
    view.setFloat64(20, 100.0, false);
    view.setUint32(28, hashStringToUint32("req-stale"), false);

    // 1. Late chunk while idle/interrupted is dropped
    manager.handleBinaryChunk(buffer);
    expect(manager.getState()).toBe("INTERRUPTED");
    expect(mockSourceNode.start).not.toHaveBeenCalled();

    // 2. Late chunk from req-stale still dropped even if a new stream req-fresh starts
    manager.onTtsStart("req-fresh", 24000, 1);
    manager.handleBinaryChunk(buffer);
    expect(manager.getState()).toBe("BUFFERING");
    expect(mockSourceNode.start).not.toHaveBeenCalled();
  });
});
