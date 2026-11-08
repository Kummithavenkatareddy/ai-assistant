/**
 * AudioInputManager: Dedicated frontend microphone owner and audio capture manager for SAM.
 * 
 * Invariants:
 * - Single physical microphone owner in desktop/browser modes.
 * - Manages explicit permission requests and device lifecycle.
 * - Captures continuous 16kHz mono PCM16 frames (80ms / 1280 samples) via AudioWorklet.
 * - Provides real-time audio analysis (RMS, peak, normalized level) for the Voice Orb.
 * - Transports binary SAM1 frames over WebSocket to backend Ingress.
 * - Bounded queue prevents memory leaks on disconnect.
 */

import { packAudioInputFrame } from "./audioProtocol";
import { WORKLET_PROCESSOR_NAME, createAudioWorkletUrl } from "./AudioWorkletCode";
import { webSocketService } from "../websocketService";

export type AudioInputLifecycleState =
  | "UNINITIALIZED"
  | "PERMISSION_REQUIRED"
  | "REQUESTING_PERMISSION"
  | "READY"
  | "LISTENING"
  | "STOPPING"
  | "STOPPED";

export type AudioInputError =
  | "PERMISSION_DENIED"
  | "DEVICE_NOT_FOUND"
  | "DEVICE_BUSY"
  | "DEVICE_UNAVAILABLE"
  | "INITIALIZATION_FAILED"
  | "STREAM_INTERRUPTED"
  | null;

export interface AudioInputTelemetry {
  rms: number;
  peak: number;
  normalizedLevel: number;
  isSpeech: boolean;
}

export type StateListener = (state: AudioInputLifecycleState, error: AudioInputError) => void;
export type TelemetryListener = (telemetry: AudioInputTelemetry) => void;
export type FrameListener = (pcm16: Int16Array, rms: number, sequence: number) => void;

const MAX_QUEUE_DEPTH = 50; // Bounded buffer: max 50 frames (~4 seconds)

export class AudioInputManager {
  private static instance: AudioInputManager | null = null;

  private lifecycleState: AudioInputLifecycleState = "UNINITIALIZED";
  private currentError: AudioInputError = null;

  private audioContext: AudioContext | null = null;
  private mediaStream: MediaStream | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private workletNode: AudioWorkletNode | null = null;
  private scriptProcessorNode: ScriptProcessorNode | null = null;
  private analyserNode: AnalyserNode | null = null;
  private workletBlobUrl: string | null = null;

  private selectedDeviceId: string = "";
  private availableDevices: MediaDeviceInfo[] = [];

  private sequenceNumber: number = 0;
  private droppedFramesCount: number = 0;
  private outgoingQueue: ArrayBuffer[] = [];
  private isMuted: boolean = false;
  private sessionId: string = "";

  private stateListeners: Set<StateListener> = new Set();
  private telemetryListeners: Set<TelemetryListener> = new Set();
  private frameListeners: Set<FrameListener> = new Set();

  private analysisInterval: any = null;
  private smoothedLevel: number = 0;

  private constructor() {
    this.checkInitialPermissionState();
  }

  public static getInstance(): AudioInputManager {
    if (!AudioInputManager.instance) {
      AudioInputManager.instance = new AudioInputManager();
    }
    return AudioInputManager.instance;
  }

  public getState(): AudioInputLifecycleState {
    return this.lifecycleState;
  }

  public getError(): AudioInputError {
    return this.currentError;
  }

  public isCapturing(): boolean {
    return this.lifecycleState === "LISTENING";
  }

  public isListeningMuted(): boolean {
    return this.isMuted;
  }

  public getSelectedDeviceId(): string {
    return this.selectedDeviceId;
  }

  public getAvailableDevices(): MediaDeviceInfo[] {
    return [...this.availableDevices];
  }

  public setSessionId(id: string): void {
    this.sessionId = id;
  }

  public subscribeState(listener: StateListener): () => void {
    this.stateListeners.add(listener);
    listener(this.lifecycleState, this.currentError);
    return () => {
      this.stateListeners.delete(listener);
    };
  }

  public subscribeTelemetry(listener: TelemetryListener): () => void {
    this.telemetryListeners.add(listener);
    return () => {
      this.telemetryListeners.delete(listener);
    };
  }

  public subscribeFrames(listener: FrameListener): () => void {
    this.frameListeners.add(listener);
    return () => {
      this.frameListeners.delete(listener);
    };
  }

  private setLifecycle(state: AudioInputLifecycleState, error: AudioInputError = null): void {
    this.lifecycleState = state;
    this.currentError = error;
    this.stateListeners.forEach((fn) => {
      try {
        fn(state, error);
      } catch (err) {
        console.error("[AudioInputManager] State listener error:", err);
      }
    });
  }

  /**
   * Probes initial permissions without calling getUserMedia.
   */
  private async checkInitialPermissionState(): Promise<void> {
    try {
      if (typeof navigator !== "undefined" && navigator.permissions && navigator.permissions.query) {
        try {
          const status = await navigator.permissions.query({ name: "microphone" as any });
          if (status.state === "granted") {
            this.setLifecycle("READY");
          } else if (status.state === "denied") {
            this.setLifecycle("PERMISSION_REQUIRED", "PERMISSION_DENIED");
          } else {
            this.setLifecycle("PERMISSION_REQUIRED");
          }
          status.onchange = () => {
            if (status.state === "granted" && this.lifecycleState === "PERMISSION_REQUIRED") {
              this.setLifecycle("READY");
            } else if (status.state === "denied") {
              this.setLifecycle("PERMISSION_REQUIRED", "PERMISSION_DENIED");
            }
          };
          return;
        } catch {
          // Permissions API query for microphone not supported in all browsers/webviews
        }
      }
      this.setLifecycle("PERMISSION_REQUIRED");
    } catch {
      this.setLifecycle("PERMISSION_REQUIRED");
    }
  }

  /**
   * Refreshes list of connected audio input devices.
   */
  public async enumerateDevices(): Promise<MediaDeviceInfo[]> {
    if (typeof navigator === "undefined" || !navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
      return [];
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      this.availableDevices = devices.filter((d) => d.kind === "audioinput");
      return this.availableDevices;
    } catch (err) {
      console.warn("[AudioInputManager] Failed to enumerate devices:", err);
      return [];
    }
  }

  /**
   * Selects an explicit microphone device.
   */
  public async selectDevice(deviceId: string): Promise<void> {
    if (this.selectedDeviceId === deviceId) return;
    this.selectedDeviceId = deviceId;
    if (this.lifecycleState === "LISTENING") {
      // Re-acquire with selected device
      await this.stopListening();
      await this.startListening();
    }
  }

  /**
   * Ensures an active, resumed AudioContext.
   */
  private getOrCreateAudioContext(): AudioContext {
    if (!this.audioContext || this.audioContext.state === "closed") {
      const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
      this.audioContext = new AudioCtx({ latencyHint: "interactive" });
    }
    if (this.audioContext.state === "suspended") {
      this.audioContext.resume().catch((err) => {
        console.warn("[AudioInputManager] AudioContext resume failed:", err);
      });
    }
    return this.audioContext;
  }

  /**
   * Explicit user action to request microphone permission and acquire stream.
   */
  public async requestPermission(): Promise<boolean> {
    if (typeof navigator === "undefined" || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      this.setLifecycle("STOPPED", "DEVICE_UNAVAILABLE");
      return false;
    }

    if (this.mediaStream && this.mediaStream.active) {
      this.setLifecycle("READY");
      return true;
    }

    this.setLifecycle("REQUESTING_PERMISSION");

    try {
      const constraints: MediaStreamConstraints = {
        audio: {
          deviceId: this.selectedDeviceId ? { exact: this.selectedDeviceId } : undefined,
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
        video: false,
      };

      const stream = await navigator.mediaDevices.getUserMedia(constraints);
      this.mediaStream = stream;

      // Handle stream interruptions / track ends
      stream.getAudioTracks().forEach((track) => {
        track.onended = () => {
          console.warn("[AudioInputManager] Microphone track ended unexpectedly.");
          this.handleStreamInterrupted();
        };
      });

      await this.enumerateDevices();
      this.setLifecycle("READY");
      return true;
    } catch (err: any) {
      console.error("[AudioInputManager] getUserMedia error:", err);
      if (err.name === "NotAllowedError" || err.name === "PermissionDeniedError") {
        this.setLifecycle("PERMISSION_REQUIRED", "PERMISSION_DENIED");
      } else if (err.name === "NotFoundError" || err.name === "DevicesNotFoundError") {
        this.setLifecycle("PERMISSION_REQUIRED", "DEVICE_NOT_FOUND");
      } else if (err.name === "NotReadableError" || err.name === "TrackStartError") {
        this.setLifecycle("PERMISSION_REQUIRED", "DEVICE_BUSY");
      } else {
        this.setLifecycle("PERMISSION_REQUIRED", "INITIALIZATION_FAILED");
      }
      return false;
    }
  }

  /**
   * Starts continuous audio capture and transport.
   */
  public async startListening(): Promise<boolean> {
    if (this.lifecycleState === "LISTENING") {
      this.isMuted = false;
      return true;
    }

    if (!this.mediaStream || !this.mediaStream.active) {
      const granted = await this.requestPermission();
      if (!granted || !this.mediaStream) {
        return false;
      }
    }

    try {
      const ctx = this.getOrCreateAudioContext();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }

      // Teardown previous nodes if any
      this.teardownCaptureNodes();

      // Create Source Node
      this.sourceNode = ctx.createMediaStreamSource(this.mediaStream);

      // Create Analyser Node for real-time visualization
      this.analyserNode = ctx.createAnalyser();
      this.analyserNode.fftSize = 256;
      this.analyserNode.smoothingTimeConstant = 0.3;
      this.sourceNode.connect(this.analyserNode);

      // Set up capture via AudioWorklet (with ScriptProcessor fallback)
      await this.setupWorkletPipeline(ctx);

      this.isMuted = false;
      this.sequenceNumber = 0;
      this.setLifecycle("LISTENING");

      // Notify backend that audio session is starting
      webSocketService.sendMessage({
        type: "AUDIO_SESSION_START",
        sample_rate: 16000,
        channels: 1,
        encoding: "pcm_s16le",
      });

      this.startTelemetryAnalysis();
      return true;
    } catch (err: any) {
      console.error("[AudioInputManager] Failed to start listening pipeline:", err);
      this.setLifecycle("READY", "INITIALIZATION_FAILED");
      return false;
    }
  }

  /**
   * Sets up AudioWorklet pipeline or falls back to ScriptProcessor.
   */
  private async setupWorkletPipeline(ctx: AudioContext): Promise<void> {
    let workletSuccess = false;

    if (ctx.audioWorklet) {
      try {
        if (!this.workletBlobUrl) {
          this.workletBlobUrl = createAudioWorkletUrl();
        }
        await ctx.audioWorklet.addModule(this.workletBlobUrl);

        this.workletNode = new AudioWorkletNode(ctx, WORKLET_PROCESSOR_NAME);
        this.workletNode.port.onmessage = (event) => {
          if (event.data && event.data.type === "audio-frame") {
            const pcm16 = new Int16Array(event.data.pcm);
            const rms = event.data.rms || 0.0;
            this.handleCapturedFrame(pcm16, rms);
          }
        };

        this.workletNode.port.postMessage({
          type: "configure",
          sampleRate: ctx.sampleRate,
        });

        this.sourceNode?.connect(this.workletNode);
        workletSuccess = true;
      } catch (workletErr) {
        console.warn("[AudioInputManager] AudioWorklet setup failed, falling back to ScriptProcessor:", workletErr);
      }
    }

    if (!workletSuccess) {
      this.setupScriptProcessorPipeline(ctx);
    }
  }

  /**
   * Fallback capture pipeline using ScriptProcessorNode.
   */
  private setupScriptProcessorPipeline(ctx: AudioContext): void {
    const bufferSize = 2048;
    this.scriptProcessorNode = ctx.createScriptProcessor(bufferSize, 1, 1);

    const targetRate = 16000;
    const chunkSize = 1280;
    const accumulator: number[] = [];

    this.scriptProcessorNode.onaudioprocess = (event) => {
      if (this.lifecycleState !== "LISTENING") return;

      const input = event.inputBuffer.getChannelData(0);
      const ratio = ctx.sampleRate / targetRate;

      // Resample down to 16kHz
      let pos = 0;
      while (pos < input.length - 1) {
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const s0 = input[idx];
        const s1 = input[idx + 1];
        const sample = s0 + frac * (s1 - s0);
        accumulator.push(sample);

        if (accumulator.length >= chunkSize) {
          const frameSamples = accumulator.splice(0, chunkSize);
          const pcm16 = new Int16Array(chunkSize);
          let sumSq = 0;

          for (let i = 0; i < chunkSize; i++) {
            const s = Math.max(-1.0, Math.min(1.0, frameSamples[i]));
            const s16 = s < 0 ? Math.round(s * 32768) : Math.round(s * 32767);
            pcm16[i] = s16;
            const norm = s16 / 32768.0;
            sumSq += norm * norm;
          }

          const rms = Math.sqrt(sumSq / chunkSize);
          this.handleCapturedFrame(pcm16, rms);
        }

        pos += ratio;
      }
    };

    this.sourceNode?.connect(this.scriptProcessorNode);
    // Connect to destination to ensure onaudioprocess fires (with zero gain or muted)
    const silentGain = ctx.createGain();
    silentGain.gain.value = 0;
    this.scriptProcessorNode.connect(silentGain);
    silentGain.connect(ctx.destination);
  }

  /**
   * Processes each captured 1280-sample 16kHz frame.
   */
  private handleCapturedFrame(pcm16: Int16Array, rms: number): void {
    if (this.lifecycleState !== "LISTENING") return;

    const seq = this.sequenceNumber++;
    const nowSec = Date.now() / 1000.0;

    // Distribute to local frame listeners
    this.frameListeners.forEach((fn) => {
      try {
        fn(pcm16, rms, seq);
      } catch (err) {
        console.error("[AudioInputManager] Frame listener error:", err);
      }
    });

    // Do not transmit to backend if muted
    if (this.isMuted) return;

    // Pack into binary SAM1 packet
    const binaryFrame = packAudioInputFrame(pcm16, seq, nowSec, this.sessionId, false);

    // Queue / Send over WebSocket
    this.sendOrQueueFrame(binaryFrame);
  }

  /**
   * Transmits binary audio frame or drops if backpressure limit exceeded.
   */
  private sendOrQueueFrame(frame: ArrayBuffer): void {
    if (webSocketService.getStatus() === "CONNECTED") {
      // Flush queued frames if any (respecting max burst)
      while (this.outgoingQueue.length > 0) {
        const queued = this.outgoingQueue.shift();
        if (queued) {
          webSocketService.sendBinary(queued);
        }
      }
      webSocketService.sendBinary(frame);
    } else {
      // Bounded buffer during disconnect
      if (this.outgoingQueue.length >= MAX_QUEUE_DEPTH) {
        this.outgoingQueue.shift(); // Drop oldest frame
        this.droppedFramesCount++;
      }
      this.outgoingQueue.push(frame);
    }
  }

  /**
   * Continuous telemetry analysis loop for voice orb reactivity (20-30Hz).
   */
  private startTelemetryAnalysis(): void {
    if (this.analysisInterval) {
      clearInterval(this.analysisInterval);
    }

    const dataArray = new Uint8Array(128);

    this.analysisInterval = setInterval(() => {
      if (this.lifecycleState !== "LISTENING" || !this.analyserNode) {
        this.smoothedLevel = 0;
        this.telemetryListeners.forEach((fn) =>
          fn({ rms: 0, peak: 0, normalizedLevel: 0, isSpeech: false })
        );
        return;
      }

      if (this.isMuted) {
        this.smoothedLevel = 0;
        this.telemetryListeners.forEach((fn) =>
          fn({ rms: 0, peak: 0, normalizedLevel: 0, isSpeech: false })
        );
        return;
      }

      this.analyserNode.getByteTimeDomainData(dataArray);

      let sumSq = 0;
      let peak = 0;
      for (let i = 0; i < dataArray.length; i++) {
        const norm = (dataArray[i] - 128) / 128.0;
        sumSq += norm * norm;
        const abs = Math.abs(norm);
        if (abs > peak) peak = abs;
      }
      const rms = Math.sqrt(sumSq / dataArray.length);

      // Normalization and smoothing
      const instantLevel = Math.min(1.0, rms * 4.0);
      this.smoothedLevel = this.smoothedLevel * 0.7 + instantLevel * 0.3;
      const isSpeech = rms > 0.02;

      const telemetry: AudioInputTelemetry = {
        rms: Number(rms.toFixed(4)),
        peak: Number(peak.toFixed(4)),
        normalizedLevel: Number(this.smoothedLevel.toFixed(3)),
        isSpeech,
      };

      this.telemetryListeners.forEach((fn) => {
        try {
          fn(telemetry);
        } catch (err) {
          console.error("[AudioInputManager] Telemetry listener error:", err);
        }
      });
    }, 40); // 25Hz
  }

  /**
   * Mute / Unmute capture without tearing down media stream.
   */
  public setMuted(muted: boolean): void {
    this.isMuted = muted;
    webSocketService.sendMessage({
      type: "SET_MIC_LISTENING",
      enabled: !muted,
    });
  }

  public toggleMute(): boolean {
    this.setMuted(!this.isMuted);
    return !this.isMuted;
  }

  /**
   * Stops listening and cleans up nodes while preserving media stream for fast restart.
   */
  public async stopListening(): Promise<void> {
    if (this.lifecycleState !== "LISTENING" && this.lifecycleState !== "REQUESTING_PERMISSION") {
      return;
    }

    this.setLifecycle("STOPPING");

    if (this.analysisInterval) {
      clearInterval(this.analysisInterval);
      this.analysisInterval = null;
    }

    this.teardownCaptureNodes();
    this.outgoingQueue = [];

    // Notify backend
    webSocketService.sendMessage({
      type: "AUDIO_SESSION_STOP",
    });

    this.setLifecycle("READY");
  }

  /**
   * Complete shutdown releasing physical microphone hardware and tracks.
   */
  public cleanup(): void {
    this.stopListening().catch(() => {});

    if (this.mediaStream) {
      this.mediaStream.getTracks().forEach((track) => {
        track.stop();
      });
      this.mediaStream = null;
    }

    if (this.workletBlobUrl) {
      URL.revokeObjectURL(this.workletBlobUrl);
      this.workletBlobUrl = null;
    }

    if (this.audioContext && this.audioContext.state !== "closed") {
      this.audioContext.close().catch(() => {});
      this.audioContext = null;
    }

    this.setLifecycle("STOPPED");
  }

  private teardownCaptureNodes(): void {
    if (this.workletNode) {
      this.workletNode.disconnect();
      this.workletNode = null;
    }
    if (this.scriptProcessorNode) {
      this.scriptProcessorNode.disconnect();
      this.scriptProcessorNode = null;
    }
    if (this.analyserNode) {
      this.analyserNode.disconnect();
      this.analyserNode = null;
    }
    if (this.sourceNode) {
      this.sourceNode.disconnect();
      this.sourceNode = null;
    }
  }

  private handleStreamInterrupted(): void {
    this.teardownCaptureNodes();
    if (this.mediaStream) {
      this.mediaStream.getTracks().forEach((t) => t.stop());
      this.mediaStream = null;
    }
    this.setLifecycle("PERMISSION_REQUIRED", "STREAM_INTERRUPTED");
  }
}

export const audioInputManager = AudioInputManager.getInstance();

