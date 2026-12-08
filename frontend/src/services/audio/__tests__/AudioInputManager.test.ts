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

    (global as any).AudioContext = vi.fn().mockImplementation(function () {
      return mockContext;
    });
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

  it("discards stale offline queue and resets sequence on reconnect", () => {
    const wsSpy = vi.spyOn(webSocketService, "sendMessage").mockReturnValue(true);
    manager.setSessionId("sess-before");
    manager.resetForReconnect("sess-after");
    expect(manager.getQueueDepth()).toBe(0);
    expect(wsSpy).not.toThrow;
  });

  it("prefers physical microphone over virtual AudioRelay driver when unselected", async () => {
    (navigator.mediaDevices.enumerateDevices as any).mockResolvedValue([
      { kind: "audioinput", deviceId: "virt-14", label: "Virtual Mic (Virtual Mic for AudioRelay)" },
      { kind: "audioinput", deviceId: "phys-15", label: "Microphone Array (Intel Smart Sound Technology)" },
    ]);
    await manager.selectDevice("");
    const ok = await manager.requestPermission();
    expect(ok).toBe(true);
    expect(manager.getSelectedDeviceId()).toBe("phys-15");
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledWith(
      expect.objectContaining({
        audio: expect.objectContaining({
          deviceId: { exact: "phys-15" },
        }),
      })
    );
  });

  it("ignores default/communications aliases in favor of concrete physical device ID even when virtual default is acquired first", async () => {
    // 1st enumerate (pre-permission) returns empty labels; 2nd (post-permission) exposes aliases + virtual + real hardware
    let enumCalls = 0;
    (navigator.mediaDevices.enumerateDevices as any).mockImplementation(async () => {
      enumCalls += 1;
      if (enumCalls === 1) {
        return [{ kind: "audioinput", deviceId: "", label: "" }];
      }
      return [
        { kind: "audioinput", deviceId: "default", label: "Default - Virtual Mic (Virtual Mic for AudioRelay)" },
        { kind: "audioinput", deviceId: "communications", label: "Communications - Microphone Array (Intel Smart Sound Technology)" },
        { kind: "audioinput", deviceId: "virt-14", label: "Virtual Mic (Virtual Mic for AudioRelay)" },
        { kind: "audioinput", deviceId: "hw-intel-15", label: "Microphone Array (Intel Smart Sound Technology)" },
      ];
    });

    const virtTrack = {
      stop: vi.fn(),
      kind: "audio",
      readyState: "live",
      label: "Default - Virtual Mic (Virtual Mic for AudioRelay)",
      getSettings: () => ({ deviceId: "default" }),
      onended: null,
    };
    const physTrack = {
      stop: vi.fn(),
      kind: "audio",
      readyState: "live",
      label: "Microphone Array (Intel Smart Sound Technology)",
      getSettings: () => ({ deviceId: "hw-intel-15", sampleRate: 48000, channelCount: 1 }),
      onended: null,
    };
    (navigator.mediaDevices.getUserMedia as any)
      .mockResolvedValueOnce({ active: true, getTracks: () => [virtTrack], getAudioTracks: () => [virtTrack] })
      .mockResolvedValueOnce({ active: true, getTracks: () => [physTrack], getAudioTracks: () => [physTrack] });

    await manager.selectDevice("");
    const ok = await manager.requestPermission();
    expect(ok).toBe(true);
    expect(virtTrack.stop).toHaveBeenCalled();
    expect(manager.getSelectedDeviceId()).toBe("hw-intel-15");
    expect(manager.getCaptureDiagnostics().isAliasDevice).toBe(false);
    expect(manager.getCaptureDiagnostics().selectionPolicy).toBe("auto_physical");
  });

  it("recovers cleanly from invalid or stale saved device IDs", async () => {
    const store: Record<string, string> = {
      "sam.audio.selectedInputDeviceId": "stale-unplugged-id",
      "sam.audio.explicitInputDevice": "true",
    };
    (global as any).window.localStorage = {
      getItem: (k: string) => store[k] ?? null,
      setItem: (k: string, v: string) => { store[k] = v; },
      removeItem: (k: string) => { delete store[k]; },
    };
    (navigator.mediaDevices.enumerateDevices as any).mockResolvedValue([
      { kind: "audioinput", deviceId: "phys-fresh", label: "USB Headset Microphone" },
    ]);

    manager.syncPersistedPreference();
    const ok = await manager.requestPermission();
    expect(ok).toBe(true);
    expect(manager.getSelectedDeviceId()).toBe("phys-fresh");
  });

  it("preserves explicit user virtual device selection when chosen in Settings", async () => {
    (navigator.mediaDevices.enumerateDevices as any).mockResolvedValue([
      { kind: "audioinput", deviceId: "virt-relay", label: "Virtual Mic (Virtual Mic for AudioRelay)" },
      { kind: "audioinput", deviceId: "phys-hw", label: "Realtek Microphone" },
    ]);
    const virtTrack = {
      stop: vi.fn(),
      kind: "audio",
      readyState: "live",
      label: "Virtual Mic (Virtual Mic for AudioRelay)",
      getSettings: () => ({ deviceId: "virt-relay" }),
      onended: null,
    };
    (navigator.mediaDevices.getUserMedia as any).mockResolvedValue({
      active: true,
      getTracks: () => [virtTrack],
      getAudioTracks: () => [virtTrack],
    });

    await manager.selectDevice("virt-relay");
    const ok = await manager.requestPermission();
    expect(ok).toBe(true);
    expect(manager.getSelectedDeviceId()).toBe("virt-relay");
    expect(manager.getCaptureDiagnostics().explicitSelection).toBe(true);
    expect(manager.getCaptureDiagnostics().selectionPolicy).toBe("explicit_user");
  });

  it("tears down stream, increments captureGeneration and emits new AUDIO_SESSION_START when switching active mic", async () => {
    const wsSpy = vi.spyOn(webSocketService, "sendMessage").mockReturnValue(true);
    (navigator.mediaDevices.enumerateDevices as any).mockResolvedValue([
      { kind: "audioinput", deviceId: "mic-1", label: "Built-in Mic" },
      { kind: "audioinput", deviceId: "mic-2", label: "External USB Mic" },
    ]);
    await manager.selectDevice("mic-1");
    const started = await manager.startListening();
    expect(started).toBe(true);
    const genBefore = manager.getCaptureDiagnostics().captureGeneration;

    await manager.selectDevice("mic-2");
    expect(mockTrack.stop).toHaveBeenCalled();
    expect(manager.getCaptureDiagnostics().captureGeneration).toBeGreaterThan(genBefore);
    expect(wsSpy).toHaveBeenCalledWith(expect.objectContaining({ type: "AUDIO_SESSION_STOP" }));
    expect(wsSpy).toHaveBeenCalledWith(expect.objectContaining({ type: "AUDIO_SESSION_START" }));
  });

  it("does not advance sequenceNumber while muted so unmute never triggers false frame drops", async () => {
    vi.spyOn(webSocketService, "getStatus").mockReturnValue("CONNECTED");
    const wsSpy = vi.spyOn(webSocketService, "sendBinary").mockReturnValue(true);
    await manager.startListening();

    const pcm = new Int16Array(1280).fill(500);
    (manager as any).handleCapturedFrame(pcm, 0.05);
    expect((manager as any).sequenceNumber).toBe(1);

    manager.setMuted(true);
    for (let i = 0; i < 10; i++) {
      (manager as any).handleCapturedFrame(pcm, 0.05);
    }
    expect((manager as any).sequenceNumber).toBe(1);
    expect(wsSpy).toHaveBeenCalledTimes(1);

    manager.setMuted(false);
    (manager as any).handleCapturedFrame(pcm, 0.05);
    expect((manager as any).sequenceNumber).toBe(2);
    expect(wsSpy).toHaveBeenCalledTimes(2);
  });
});

