import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { AudioInputManager } from "../AudioInputManager";
import { webSocketService } from "../../websocketService";

describe("AudioInputManager", () => {
  let manager: AudioInputManager;
  let mockTrack: any;
  let mockStream: any;

  beforeEach(() => {
    vi.restoreAllMocks();

    mockTrack = {
      stop: vi.fn(),
      kind: "audio",
      readyState: "live",
      onended: null,
    };

    mockStream = {
      active: true,
      getTracks: vi.fn(() => [mockTrack]),
      getAudioTracks: vi.fn(() => [mockTrack]),
    };

    // Mock navigator.mediaDevices
    Object.defineProperty(global, "navigator", {
      value: {
        mediaDevices: {
          getUserMedia: vi.fn().mockResolvedValue(mockStream),
          enumerateDevices: vi.fn().mockResolvedValue([
            { kind: "audioinput", deviceId: "default-mic", label: "Built-in Microphone" },
          ]),
        },
        permissions: {
          query: vi.fn().mockResolvedValue({ state: "prompt" }),
        },
      },
      writable: true,
      configurable: true,
    });

    // Mock Web Audio API
    const mockContext = {
      state: "running",
      sampleRate: 48000,
      createMediaStreamSource: vi.fn().mockReturnValue({
        connect: vi.fn(),
        disconnect: vi.fn(),
      }),
      createAnalyser: vi.fn().mockReturnValue({
        fftSize: 256,
        smoothingTimeConstant: 0.3,
        connect: vi.fn(),
        disconnect: vi.fn(),
        getByteTimeDomainData: vi.fn(),
      }),
      createScriptProcessor: vi.fn().mockReturnValue({
        connect: vi.fn(),
        disconnect: vi.fn(),
        onaudioprocess: null,
      }),
      createGain: vi.fn().mockReturnValue({
        gain: { value: 0 },
        connect: vi.fn(),
      }),
      destination: {},
      resume: vi.fn().mockResolvedValue(undefined),
      close: vi.fn().mockResolvedValue(undefined),
    };

    (global as any).AudioContext = vi.fn().mockImplementation(() => mockContext);
    (global as any).window = {
      AudioContext: (global as any).AudioContext,
    };

    manager = AudioInputManager.getInstance();
  });

  afterEach(() => {
    manager.cleanup();
  });

  it("requests microphone permission explicitly and transitions to READY", async () => {
    const states: string[] = [];
    const unsub = manager.subscribeState((st) => states.push(st));

    const granted = await manager.requestPermission();
    expect(granted).toBe(true);
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1);
    expect(manager.getState()).toBe("READY");

    unsub();
  });

  it("handles permission denial gracefully without crash", async () => {
    const permError = new Error("Permission denied");
    permError.name = "NotAllowedError";
    (navigator.mediaDevices.getUserMedia as any).mockRejectedValueOnce(permError);

    const granted = await manager.requestPermission();
    expect(granted).toBe(false);
    expect(manager.getState()).toBe("PERMISSION_REQUIRED");
    expect(manager.getError()).toBe("PERMISSION_DENIED");
  });

  it("handles missing audio device gracefully", async () => {
    const notFoundError = new Error("No device found");
    notFoundError.name = "NotFoundError";
    (navigator.mediaDevices.getUserMedia as any).mockRejectedValueOnce(notFoundError);

    const granted = await manager.requestPermission();
    expect(granted).toBe(false);
    expect(manager.getError()).toBe("DEVICE_NOT_FOUND");
  });

  it("prevents duplicate stream acquisition when already acquired", async () => {
    await manager.requestPermission();
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1);

    // Call requestPermission again
    await manager.requestPermission();
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1);
  });

  it("stops all media tracks on cleanup", async () => {
    await manager.requestPermission();
    manager.cleanup();
    expect(mockTrack.stop).toHaveBeenCalled();
    expect(manager.getState()).toBe("STOPPED");
  });

  it("toggles mute state and emits SET_MIC_LISTENING over WebSocket", async () => {
    const wsSpy = vi.spyOn(webSocketService, "sendMessage").mockReturnValue(true);

    manager.setMuted(true);
    expect(manager.isListeningMuted()).toBe(true);
    expect(wsSpy).toHaveBeenCalledWith({
      type: "SET_MIC_LISTENING",
      enabled: false,
    });

    manager.toggleMute();
    expect(manager.isListeningMuted()).toBe(false);
    expect(wsSpy).toHaveBeenCalledWith({
      type: "SET_MIC_LISTENING",
      enabled: true,
    });
  });

  it("enumerates available microphone devices", async () => {
    const devices = await manager.enumerateDevices();
    expect(devices.length).toBe(1);
    expect(devices[0].deviceId).toBe("default-mic");
  });
});

