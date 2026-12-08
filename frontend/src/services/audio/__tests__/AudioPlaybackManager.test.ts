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

  it("stops stale playback cleanly on WS reconnect without auto-resuming", () => {
    manager.onTtsStart("req-before-drop", 24000, 1);
    manager.setSessionId("sess-rec");
    manager.resetForReconnect();
    expect(manager.getState()).toBe("IDLE");
    expect(manager.isSpeaking()).toBe(false);
    expect(manager.getActiveRequestId()).toBeNull();
  });

  it("enforces prefix cancellation, generation floor, and emits PLAYBACK_STOPPED_ACK", () => {
    const wsSpy = vi.spyOn(webSocketService, "sendMessage").mockReturnValue(true);

    manager.onTtsStart("req-gen5-s1", 24000, 1, {
      sessionId: "sess-ui",
      responseGeneration: 5,
    });

    manager.stopPlayback("INTERRUPTED", "req-gen5", {
      sessionId: "sess-ui",
      responseGeneration: 5,
    });

    expect(manager.getState()).toBe("INTERRUPTED");
    expect(mockSourceNode.stop).not.toHaveBeenCalled();
    expect(wsSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        type: "PLAYBACK_STOPPED_ACK",
        request_id: "req-gen5",
        response_generation: 5,
      })
    );

    // Late stream from same or lower generation must be ignored
    manager.onTtsStart("req-gen5-late", 24000, 1, { responseGeneration: 5 });
    expect(manager.getActiveRequestId()).toBeNull();
    expect(manager.getState()).toBe("INTERRUPTED");

    // Newer generation plays normally
    manager.onTtsStart("req-gen6", 24000, 1, { responseGeneration: 6 });
    expect(manager.getActiveRequestId()).toBe("req-gen6");
    expect(manager.getState()).toBe("BUFFERING");
  });

  it("deduplicates repeated stopPlayback ACKs across interrupt events and ignores stale/empty stops", () => {
    manager.resetForReconnect();
    const wsSpy = vi.spyOn(webSocketService, "sendMessage").mockReturnValue(true);

    manager.onTtsStart("TTS-000010", 24000, 1, {
      sessionId: "sess-1",
      responseGeneration: 3,
    });

    // Simulate three rapid interrupt dispatches: VOICE_BARGE_IN_DETECTED, VOICE_RESPONSE_INTERRUPTED, TTS_AUDIO_CANCEL
    manager.stopPlayback("INTERRUPTED", "TTS-000010", { sessionId: "sess-1", responseGeneration: 3 });
    manager.stopPlayback("INTERRUPTED", "TTS-000010", { sessionId: "sess-1", responseGeneration: 3 });
    manager.stopPlayback("INTERRUPTED", undefined, { sessionId: "sess-1", responseGeneration: 3 });
    // Bare empty STOP with no active audio must also not emit ACK
    manager.stopPlayback("INTERRUPTED");

    const stopAcks = wsSpy.mock.calls.filter((c) => c[0]?.type === "PLAYBACK_STOPPED_ACK");
    expect(stopAcks).toHaveLength(1);
    expect(stopAcks[0][0]).toEqual(
      expect.objectContaining({
        type: "PLAYBACK_STOPPED_ACK",
        request_id: "TTS-000010",
        response_generation: 3,
      })
    );

    // Start newer generation 4 and verify older generation 2 cannot stop or emit ACK
    manager.onTtsStart("TTS-000011", 24000, 1, {
      sessionId: "sess-1",
      responseGeneration: 4,
    });
    manager.stopPlayback("INTERRUPTED", "TTS-000009", { sessionId: "sess-1", responseGeneration: 2 });
    expect(manager.getActiveRequestId()).toBe("TTS-000011");
    expect(manager.getState()).toBe("BUFFERING");
  });
});
