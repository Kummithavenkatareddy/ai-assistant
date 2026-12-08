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

export interface AudioSignalDiagnostics {
  stage: string;
  rawRms: number;
  rawPeak: number;
  rawNonzeroRatio: number;
  rawSampleRate: number;
  rawChannels: number;
  pcmRms: number;
  pcmPeak: number;
  pcmNonzeroRatio: number;
  pcmClippingRatio: number;
  sampleCount: number;
  sampleRate: number;
  sequence: number;
  intervalMs: number;
  packetBytes: number;
  updatedAtMs: number;
}

export interface AudioCaptureDiagnostics {
  deviceId: string;
  deviceLabel: string;
  isVirtualDevice: boolean;
  isAliasDevice: boolean;
  explicitSelection: boolean;
  selectionPolicy: "explicit_user" | "auto_physical" | "default_fallback" | "virtual_fallback";
  captureGeneration: number;
  trackReadyState: string;
  trackMuted: boolean;
  trackSampleRate: number | null;
  trackChannelCount: number | null;
  contextState: string;
  contextSampleRate: number | null;
  captureMode: "worklet" | "scriptprocessor" | "none";
}

export function isVirtualAudioDeviceLabel(label: string): boolean {
  const clean = (label || "").toLowerCase();
  if (!clean) return false;
  return /virtual|audiorelay|vb-audio|vb-cable|cable\s*(?:output|input)|voicemeeter|blackhole|soundflower|stereo\s*mix|loopback/i.test(clean);
}

export function isBrowserAudioDeviceAlias(deviceId?: string | null, label?: string | null): boolean {
  const cleanId = (deviceId || "").trim().toLowerCase();
  const cleanLabel = (label || "").trim().toLowerCase();
  return (
    cleanId === "default" ||
    cleanId === "communications" ||
    /^(?:default|communications)\s*-\s*/i.test(cleanLabel)
  );
}

const STORAGE_DEVICE_KEY = "sam.audio.selectedInputDeviceId";
const STORAGE_EXPLICIT_KEY = "sam.audio.explicitInputDevice";

export type StateListener = (state: AudioInputLifecycleState, error: AudioInputError) => void;
export type TelemetryListener = (telemetry: AudioInputTelemetry) => void;
export type FrameListener = (pcm16: Int16Array, rms: number, sequence: number) => void;

const MAX_QUEUE_DEPTH = 50; // Bounded buffer ceiling
const MAX_FRAME_AGE_MS = 1500; // Discard offline frames older than 1.5s to prevent stale reconnect audio bursts

interface QueuedFrame {
  frame: ArrayBuffer;
  capturedAtMs: number;
}

export class AudioInputManager {
  private static instance: AudioInputManager | null = null;

  private lifecycleState: AudioInputLifecycleState = "UNINITIALIZED";
  private currentError: AudioInputError = null;

  private audioContext: AudioContext | null = null;
  private mediaStream: MediaStream | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private workletNode: AudioWorkletNode | null = null;
  private scriptProcessorNode: ScriptProcessorNode | null = null;
  private workletSilentGainNode: GainNode | null = null;
  private analyserNode: AnalyserNode | null = null;
  private workletBlobUrl: string | null = null;

  private selectedDeviceId: string = "";
  private explicitUserSelection: boolean = false;
  private selectionPolicy: AudioCaptureDiagnostics["selectionPolicy"] = "auto_physical";
  private captureGeneration: number = 0;
  private availableDevices: MediaDeviceInfo[] = [];
  private deviceChangeListenerAttached: boolean = false;
  private captureMode: "worklet" | "scriptprocessor" | "none" = "none";
  private inFlightPermissionPromise: Promise<boolean> | null = null;
  private deviceSwitchPromise: Promise<void> | null = null;

  private sequenceNumber: number = 0;
  private droppedFramesCount: number = 0;
  private outgoingQueue: QueuedFrame[] = [];
  private isMuted: boolean = false;
  private sessionId: string = "";
  private lastSignalDiagnostics: AudioSignalDiagnostics | null = null;
  private lastFrameCapturedMs: number = 0;

  private stateListeners: Set<StateListener> = new Set();
  private telemetryListeners: Set<TelemetryListener> = new Set();
  private frameListeners: Set<FrameListener> = new Set();

  private analysisInterval: any = null;
  private smoothedLevel: number = 0;

  private constructor() {
    try {
      if (typeof window !== "undefined" && window.localStorage) {
        const savedId = window.localStorage.getItem(STORAGE_DEVICE_KEY) || "";
        const savedExplicit = window.localStorage.getItem(STORAGE_EXPLICIT_KEY) === "true";
        if (savedId && (savedExplicit || !isBrowserAudioDeviceAlias(savedId, ""))) {
          this.selectedDeviceId = savedId;
          this.explicitUserSelection = savedExplicit;
          this.selectionPolicy = savedExplicit ? "explicit_user" : "auto_physical";
        } else {
          this.selectedDeviceId = "";
          this.explicitUserSelection = false;
          this.selectionPolicy = "auto_physical";
        }
      }
    } catch {
      this.selectedDeviceId = "";
      this.explicitUserSelection = false;
    }
    this.attachDeviceChangeListener();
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

  public getQueueDepth(): number {
    return this.outgoingQueue.length;
  }

  public getDroppedFramesCount(): number {
    return this.droppedFramesCount;
  }

  public resetForReconnect(newSessionId?: string): void {
    // Discard stale offline PCM frames & reset sequence cleanly so reconnect never splices old turns
    this.droppedFramesCount += this.outgoingQueue.length;
    this.outgoingQueue = [];
    this.sequenceNumber = 0;
    if (newSessionId) {
      this.sessionId = newSessionId;
    }
    if (this.lifecycleState === "LISTENING" && webSocketService.getStatus() === "CONNECTED") {
      webSocketService.sendMessage({
        type: "AUDIO_SESSION_START",
        session_id: this.sessionId || undefined,
      });
      this.emitClientMicStatus(this.isMuted ? "MUTED" : "LISTENING", this.currentError);
    }
  }

  public getCaptureDiagnostics(): AudioCaptureDiagnostics {
    const track = this.mediaStream?.getAudioTracks()?.[0] || null;
    const settings = track && typeof track.getSettings === "function" ? track.getSettings() : {};
    const matchedLabel =
      track?.label ||
      this.availableDevices.find((d) => d.deviceId === (settings.deviceId || this.selectedDeviceId))?.label ||
      "";
    const resolvedDeviceId = String(settings.deviceId || this.selectedDeviceId || "");
    const isAlias = isBrowserAudioDeviceAlias(resolvedDeviceId, matchedLabel);
    const isVirtual = isVirtualAudioDeviceLabel(matchedLabel);
    return {
      deviceId: resolvedDeviceId,
      deviceLabel: matchedLabel,
      isVirtualDevice: isVirtual,
      isAliasDevice: isAlias,
      explicitSelection: this.explicitUserSelection,
      selectionPolicy: this.selectionPolicy,
      captureGeneration: this.captureGeneration,
      trackReadyState: track?.readyState || "none",
      trackMuted: Boolean(track?.muted),
      trackSampleRate: typeof settings.sampleRate === "number" ? settings.sampleRate : null,
      trackChannelCount: typeof settings.channelCount === "number" ? settings.channelCount : null,
      contextState: this.audioContext?.state || "none",
      contextSampleRate: this.audioContext?.sampleRate || null,
      captureMode: this.captureMode,
    };
  }

  public getSignalDiagnostics(): AudioSignalDiagnostics | null {
    return this.lastSignalDiagnostics ? { ...this.lastSignalDiagnostics } : null;
  }

  private attachDeviceChangeListener(): void {
    if (this.deviceChangeListenerAttached) return;
    if (typeof navigator === "undefined" || !navigator.mediaDevices) return;
    const handleChange = () => {
      this.enumerateDevices().then((devices) => {
        if (this.selectedDeviceId && !devices.some((d) => d.deviceId === this.selectedDeviceId)) {
          this.selectedDeviceId = "";
          if (this.lifecycleState === "LISTENING") {
            this.handleStreamInterrupted();
          }
        }
      }).catch(() => {});
    };
    if (typeof navigator.mediaDevices.addEventListener === "function") {
      navigator.mediaDevices.addEventListener("devicechange", handleChange);
      this.deviceChangeListenerAttached = true;
    } else if ("ondevicechange" in navigator.mediaDevices) {
      (navigator.mediaDevices as any).ondevicechange = handleChange;
      this.deviceChangeListenerAttached = true;
    }
  }

  private emitClientMicStatus(status: string, error: AudioInputError = null): void {
    try {
      const diag = this.getCaptureDiagnostics();
      const devLabel =
        diag.deviceLabel ||
        this.availableDevices.find((d) => d.deviceId === this.selectedDeviceId)?.label ||
        "";
      webSocketService.sendMessage({
        type: "CLIENT_MIC_STATUS",
        status,
        error: error || undefined,
        device_name: devLabel || undefined,
        session_id: this.sessionId || undefined,
        track_meta: {
          deviceId: diag.deviceId,
          deviceLabel: diag.deviceLabel,
          isVirtualDevice: diag.isVirtualDevice,
          isAliasDevice: diag.isAliasDevice,
          explicitSelection: diag.explicitSelection,
          selectionPolicy: diag.selectionPolicy,
          captureGeneration: diag.captureGeneration,
          trackReadyState: diag.trackReadyState,
          trackMuted: diag.trackMuted,
          trackSampleRate: diag.trackSampleRate,
          trackChannelCount: diag.trackChannelCount,
          contextState: diag.contextState,
          contextSampleRate: diag.contextSampleRate,
          captureMode: diag.captureMode,
        },
      });
    } catch {
      // Ignore if transport is not yet open
    }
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
    if (state === "PERMISSION_REQUIRED" && error === "PERMISSION_DENIED") {
      this.emitClientMicStatus("PERMISSION_DENIED", error);
    } else if (state === "PERMISSION_REQUIRED") {
      this.emitClientMicStatus(error ? String(error) : "PERMISSION_REQUIRED", error);
    } else if (state === "LISTENING") {
      this.emitClientMicStatus(this.isMuted ? "MUTED" : "LISTENING", error);
    } else if (state === "STOPPED") {
      this.emitClientMicStatus("STOPPED", error);
    }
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

  private choosePreferredPhysicalDevice(devices: MediaDeviceInfo[]): MediaDeviceInfo | null {
    const labeled = devices.filter((d) => Boolean(d.deviceId) && Boolean(d.label));
    if (labeled.length === 0) return null;
    const physical = labeled.filter((d) => !isVirtualAudioDeviceLabel(d.label));
    if (physical.length === 0) return null;
    // Prefer concrete hardware device IDs over Chromium "default" / "communications" aliases
    const concrete = physical.filter((d) => !isBrowserAudioDeviceAlias(d.deviceId, d.label));
    return concrete.length > 0 ? concrete[0] : physical[0];
  }

  private persistDevicePreference(deviceId: string, explicit: boolean): void {
    try {
      if (typeof window !== "undefined" && window.localStorage) {
        if (deviceId) {
          window.localStorage.setItem(STORAGE_DEVICE_KEY, deviceId);
          window.localStorage.setItem(STORAGE_EXPLICIT_KEY, explicit ? "true" : "false");
        } else {
          window.localStorage.removeItem(STORAGE_DEVICE_KEY);
          window.localStorage.removeItem(STORAGE_EXPLICIT_KEY);
        }
      }
    } catch {
      // Ignore storage failures
    }
  }

  /**
   * Reloads persisted device choice from localStorage (helpful across refresh/origin hydration).
   */
  public syncPersistedPreference(): void {
    try {
      if (typeof window !== "undefined" && window.localStorage) {
        const savedId = window.localStorage.getItem(STORAGE_DEVICE_KEY) || "";
        const savedExplicit = window.localStorage.getItem(STORAGE_EXPLICIT_KEY) === "true";
        if (savedId && (savedExplicit || !isBrowserAudioDeviceAlias(savedId, ""))) {
          this.selectedDeviceId = savedId;
          this.explicitUserSelection = savedExplicit;
          this.selectionPolicy = savedExplicit ? "explicit_user" : "auto_physical";
        }
      }
    } catch {
      // Ignore storage failures
    }
  }

  /**
   * Selects an explicit microphone device (or "" to reset to automatic physical preference).
   */
  public async selectDevice(deviceId: string): Promise<void> {
    if (this.deviceSwitchPromise) {
      await this.deviceSwitchPromise;
    }
    const runSwitch = async () => {
      const normalizedId = deviceId || "";
      const isClearing = normalizedId === "";
      if (
        !isClearing &&
        this.selectedDeviceId === normalizedId &&
        this.explicitUserSelection &&
        this.mediaStream?.active
      ) {
        return;
      }

      const wasListening = this.lifecycleState === "LISTENING";
      const wasReady = this.lifecycleState === "READY";

      this.selectedDeviceId = normalizedId;
      this.explicitUserSelection = !isClearing;
      this.selectionPolicy = isClearing ? "auto_physical" : "explicit_user";
      this.persistDevicePreference(normalizedId, this.explicitUserSelection);

      if (wasListening) {
        await this.stopListening();
      }
      if (this.mediaStream) {
        this.mediaStream.getTracks().forEach((t) => t.stop());
        this.mediaStream = null;
      }
      this.teardownCaptureNodes();
      this.captureGeneration += 1;
      this.sequenceNumber = 0;
      this.lastFrameCapturedMs = 0;
      this.outgoingQueue = [];

      if (wasListening) {
        const granted = await this.requestPermission();
        if (granted) {
          await this.startListening();
        }
      } else if (wasReady) {
        await this.requestPermission();
      }
    };

    const p = runSwitch();
    this.deviceSwitchPromise = p;
    try {
      await p;
    } finally {
      if (this.deviceSwitchPromise === p) {
        this.deviceSwitchPromise = null;
      }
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

    if (this.inFlightPermissionPromise) {
      return this.inFlightPermissionPromise;
    }

    const doAcquire = async (): Promise<boolean> => {
      this.setLifecycle("REQUESTING_PERMISSION");
      this.syncPersistedPreference();

      try {
        const preDevices = await this.enumerateDevices();
        const hasVisibleLabels = preDevices.some((d) => Boolean(d.deviceId) && Boolean(d.label));
        const hasPersistedExplicit = Boolean(this.selectedDeviceId) && this.explicitUserSelection;

        // Drop stale explicit/saved IDs that no longer exist once device IDs are visible
        if (this.selectedDeviceId && hasVisibleLabels) {
          const matchedPre = preDevices.find((d) => d.deviceId === this.selectedDeviceId);
          if (!matchedPre) {
            this.selectedDeviceId = "";
            this.explicitUserSelection = false;
            this.persistDevicePreference("", false);
          } else if (!this.explicitUserSelection && (isVirtualAudioDeviceLabel(matchedPre.label) || isBrowserAudioDeviceAlias(matchedPre.deviceId, matchedPre.label))) {
            this.selectedDeviceId = "";
          }
        }

        let requestedDeviceId = this.selectedDeviceId;
        if (!requestedDeviceId) {
          const preferredPre = this.choosePreferredPhysicalDevice(preDevices);
          if (preferredPre) {
            requestedDeviceId = preferredPre.deviceId;
            this.selectedDeviceId = preferredPre.deviceId;
            this.selectionPolicy = "auto_physical";
          }
        } else if (!this.explicitUserSelection && isBrowserAudioDeviceAlias(requestedDeviceId, "")) {
          requestedDeviceId = "";
        }

        const buildConstraints = (devId: string): MediaStreamConstraints => ({
          audio: {
            deviceId: devId ? { exact: devId } : undefined,
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
          video: false,
        });

        let stream: MediaStream;
        try {
          stream = await navigator.mediaDevices.getUserMedia(buildConstraints(requestedDeviceId));
        } catch (firstErr) {
          const errName = (firstErr as any)?.name || "";
          const canRetryDefault =
            Boolean(requestedDeviceId) &&
            (errName === "OverconstrainedError" || (errName === "NotFoundError" && hasPersistedExplicit));
          if (canRetryDefault) {
            this.selectedDeviceId = "";
            this.explicitUserSelection = false;
            this.persistDevicePreference("", false);
            stream = await navigator.mediaDevices.getUserMedia(buildConstraints(""));
          } else {
            throw firstErr;
          }
        }

        const postDevices = await this.enumerateDevices();
        const firstTrack = stream.getAudioTracks()[0];
        const trackSettings = firstTrack && typeof firstTrack.getSettings === "function" ? firstTrack.getSettings() : {};
        const trackDeviceId = String(trackSettings.deviceId || "");
        const trackLabel =
          firstTrack?.label ||
          postDevices.find((d) => d.deviceId === trackDeviceId)?.label ||
          "";

        const isVirtualAcquired = isVirtualAudioDeviceLabel(trackLabel);
        const isAliasAcquired = isBrowserAudioDeviceAlias(trackDeviceId, trackLabel);
        const allowVirtual = this.explicitUserSelection && isVirtualAcquired;

        // If user did not deliberately choose a virtual mic or browser alias, upgrade immediately to physical hardware
        if (!allowVirtual && (isVirtualAcquired || isAliasAcquired || !this.selectedDeviceId)) {
          const physical = this.choosePreferredPhysicalDevice(postDevices);
          const needSwitch = Boolean(
            physical &&
              physical.deviceId &&
              physical.deviceId !== trackDeviceId &&
              (isVirtualAcquired || isAliasAcquired || (!hasPersistedExplicit && !isBrowserAudioDeviceAlias(physical.deviceId, physical.label)))
          );
          if (needSwitch && physical) {
            console.info(`[AudioInputManager] Selecting physical microphone '${physical.label}' instead of '${trackLabel || trackDeviceId || "default"}'.`);
            stream.getTracks().forEach((t) => t.stop());
            try {
              stream = await navigator.mediaDevices.getUserMedia(buildConstraints(physical.deviceId));
              this.selectedDeviceId = physical.deviceId;
              this.selectionPolicy = "auto_physical";
              this.persistDevicePreference(physical.deviceId, false);
            } catch {
              // Explicit fallback reported clearly if constrained switch fails
              stream = await navigator.mediaDevices.getUserMedia(buildConstraints(""));
              const fbTrack = stream.getAudioTracks()[0];
              const fbSettings = fbTrack && typeof fbTrack.getSettings === "function" ? fbTrack.getSettings() : {};
              this.selectedDeviceId = String(fbSettings.deviceId || "");
              this.selectionPolicy = isVirtualAudioDeviceLabel(fbTrack?.label || "") ? "virtual_fallback" : "default_fallback";
            }
          } else if (physical && physical.deviceId === trackDeviceId) {
            this.selectedDeviceId = physical.deviceId;
            this.selectionPolicy = hasPersistedExplicit ? "explicit_user" : "auto_physical";
            if (!this.explicitUserSelection) {
              this.persistDevicePreference(physical.deviceId, false);
            }
          } else {
            this.selectedDeviceId = trackDeviceId || physical?.deviceId || this.selectedDeviceId;
            this.selectionPolicy = this.explicitUserSelection
              ? "explicit_user"
              : isVirtualAcquired
              ? "virtual_fallback"
              : "default_fallback";
          }
        } else {
          this.selectedDeviceId = trackDeviceId || this.selectedDeviceId;
          this.selectionPolicy = this.explicitUserSelection ? "explicit_user" : "auto_physical";
        }

        this.mediaStream = stream;
        this.captureGeneration += 1;

        stream.getAudioTracks().forEach((track) => {
          track.onended = () => {
            console.warn("[AudioInputManager] Microphone track ended unexpectedly.");
            this.handleStreamInterrupted();
          };
          if ("onmute" in track) {
            track.onmute = () => {
              this.emitClientMicStatus(this.isMuted ? "MUTED" : "DEVICE_UNAVAILABLE", "STREAM_INTERRUPTED");
            };
            track.onunmute = () => {
              if (this.lifecycleState === "LISTENING") {
                this.emitClientMicStatus(this.isMuted ? "MUTED" : "LISTENING", null);
              }
            };
          }
        });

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
    };

    const p = doAcquire();
    this.inFlightPermissionPromise = p;
    try {
      return await p;
    } finally {
      if (this.inFlightPermissionPromise === p) {
        this.inFlightPermissionPromise = null;
      }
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
      const startDiag = this.getCaptureDiagnostics();
      webSocketService.sendMessage({
        type: "AUDIO_SESSION_START",
        sample_rate: 16000,
        channels: 1,
        encoding: "pcm_s16le",
        capture_generation: this.captureGeneration,
        device_id: startDiag.deviceId || undefined,
        device_label: startDiag.deviceLabel || undefined,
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
            this.handleCapturedFrame(pcm16, rms, event.data);
          }
        };

        this.workletNode.port.postMessage({
          type: "configure",
          sampleRate: ctx.sampleRate,
        });

        this.sourceNode?.connect(this.workletNode);
        // Connect worklet output through zero-gain sink so WebView2/Chromium reliably pulls audio quanta
        if (typeof ctx.createGain === "function" && ctx.destination) {
          this.workletSilentGainNode = ctx.createGain();
          this.workletSilentGainNode.gain.value = 0;
          this.workletNode.connect(this.workletSilentGainNode);
          this.workletSilentGainNode.connect(ctx.destination);
        }
        this.captureMode = "worklet";
        workletSuccess = true;
      } catch (workletErr) {
        console.warn("[AudioInputManager] AudioWorklet setup failed, falling back to ScriptProcessor:", workletErr);
      }
    }

    if (!workletSuccess) {
      this.setupScriptProcessorPipeline(ctx);
      this.captureMode = "scriptprocessor";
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
  private handleCapturedFrame(pcm16: Int16Array, rms: number, rawMeta?: any): void {
    if (this.lifecycleState !== "LISTENING") return;

    // Do not advance ingress transmission sequence or transmit while intentionally muted
    if (this.isMuted) return;

    const seq = this.sequenceNumber++;
    const nowSec = Date.now() / 1000.0;
    const nowMs = typeof performance !== "undefined" ? performance.now() : Date.now();
    const intervalMs = this.lastFrameCapturedMs > 0 ? Math.max(0, nowMs - this.lastFrameCapturedMs) : 0;
    this.lastFrameCapturedMs = nowMs;

    // Distribute to local frame listeners
    this.frameListeners.forEach((fn) => {
      try {
        fn(pcm16, rms, seq);
      } catch (err) {
        console.error("[AudioInputManager] Frame listener error:", err);
      }
    });

    // Pack into binary SAM1 packet
    const binaryFrame = packAudioInputFrame(pcm16, seq, nowSec, this.sessionId, false);

    // Record bounded privacy-safe signal telemetry across stages 1-3
    let nz = rawMeta?.nonzeroRatio;
    let clip = rawMeta?.clippingRatio;
    let peak = rawMeta?.peak;
    if (nz === undefined || peak === undefined) {
      let nzCount = 0;
      let clipCount = 0;
      let maxAbs = 0;
      for (let i = 0; i < pcm16.length; i++) {
        const s = pcm16[i];
        if (s !== 0) nzCount++;
        if (s >= 32767 || s <= -32768) clipCount++;
        const a = Math.abs(s) / 32768.0;
        if (a > maxAbs) maxAbs = a;
      }
      const n = Math.max(1, pcm16.length);
      nz = nzCount / n;
      clip = clipCount / n;
      peak = maxAbs;
    }
    this.lastSignalDiagnostics = {
      stage: this.captureMode,
      rawRms: Number((rawMeta?.rawRms ?? rms).toFixed(5)),
      rawPeak: Number((rawMeta?.rawPeak ?? peak ?? 0).toFixed(5)),
      rawNonzeroRatio: Number((rawMeta?.rawNonzeroRatio ?? nz ?? 0).toFixed(4)),
      rawSampleRate: Number(rawMeta?.rawSampleRate ?? this.audioContext?.sampleRate ?? 48000),
      rawChannels: Number(rawMeta?.rawChannels ?? 1),
      pcmRms: Number(rms.toFixed(5)),
      pcmPeak: Number((peak ?? 0).toFixed(5)),
      pcmNonzeroRatio: Number((nz ?? 0).toFixed(4)),
      pcmClippingRatio: Number((clip ?? 0).toFixed(4)),
      sampleCount: pcm16.length,
      sampleRate: 16000,
      sequence: seq,
      intervalMs: Number(intervalMs.toFixed(1)),
      packetBytes: binaryFrame.byteLength,
      updatedAtMs: Date.now(),
    };

    // Queue / Send over WebSocket
    this.sendOrQueueFrame(binaryFrame);
  }

  /**
   * Transmits binary audio frame or drops if backpressure / freshness limit exceeded.
   */
  private sendOrQueueFrame(frame: ArrayBuffer): void {
    const nowMs = typeof performance !== "undefined" ? performance.now() : Date.now();
    if (webSocketService.getStatus() === "CONNECTED") {
      // Flush only fresh queued frames (discard frames captured >1.5s ago to avoid stale speech replay)
      while (this.outgoingQueue.length > 0) {
        const queued = this.outgoingQueue.shift();
        if (queued) {
          if (nowMs - queued.capturedAtMs <= MAX_FRAME_AGE_MS) {
            webSocketService.sendBinary(queued.frame);
          } else {
            this.droppedFramesCount++;
          }
        }
      }
      webSocketService.sendBinary(frame);
    } else {
      while (
        this.outgoingQueue.length > 0 &&
        nowMs - this.outgoingQueue[0].capturedAtMs > MAX_FRAME_AGE_MS
      ) {
        this.outgoingQueue.shift();
        this.droppedFramesCount++;
      }
      if (this.outgoingQueue.length >= MAX_QUEUE_DEPTH) {
        this.outgoingQueue.shift(); // Drop oldest frame
        this.droppedFramesCount++;
      }
      this.outgoingQueue.push({ frame, capturedAtMs: nowMs });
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
    this.emitClientMicStatus(muted ? "MUTED" : (this.lifecycleState === "LISTENING" ? "LISTENING" : "READY"));
    webSocketService.sendMessage({
      type: "SET_MIC_LISTENING",
      enabled: !muted,
    });
  }

  /**
   * Synchronize local mute state from backend voice control without echoing SET_MIC_LISTENING back.
   */
  public syncMutedFromBackend(muted: boolean): void {
    if (this.isMuted === muted) {
      return;
    }
    this.isMuted = muted;
    this.emitClientMicStatus(muted ? "MUTED" : (this.lifecycleState === "LISTENING" ? "LISTENING" : "READY"));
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
    if (this.workletSilentGainNode) {
      this.workletSilentGainNode.disconnect();
      this.workletSilentGainNode = null;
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
    this.captureMode = "none";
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

