/**
 * AudioPlaybackManager: Dedicated frontend speech playback manager for SAM.
 * 
 * Invariants:
 * - Frontend owns physical speaker output via Web Audio API.
 * - Receives chunked binary SAM2 audio frames from backend Kokoro TTS.
 * - Provides real-time playback audio analysis via AnalyserNode to drive Voice Orb.
 * - Authoritative for SPEAKING state (starts when playback actually starts, ends on drain).
 * - Immediate interruption / barge-in cancellation.
 * - Communicates playback lifecycle back to WebSocket / backend.
 */

import { unpackAudioOutputChunk, hashStringToUint32, AudioEncoding } from "./audioProtocol";
import { webSocketService } from "../websocketService";

export type PlaybackState =
  | "IDLE"
  | "BUFFERING"
  | "PLAYING"
  | "COMPLETED"
  | "INTERRUPTED"
  | "ERROR";

export interface PlaybackTelemetry {
  rms: number;
  peak: number;
  normalizedLevel: number;
  isSpeaking: boolean;
}

export type PlaybackStateListener = (state: PlaybackState, requestId?: string) => void;
export type PlaybackTelemetryListener = (telemetry: PlaybackTelemetry) => void;

interface QueuedChunk {
  chunkIndex: number;
  isLast: boolean;
  sampleRate: number;
  channels: number;
  pcm: Int16Array | Float32Array;
  encoding: AudioEncoding;
}

export class AudioPlaybackManager {
  private static instance: AudioPlaybackManager | null = null;

  private audioContext: AudioContext | null = null;
  private analyserNode: AnalyserNode | null = null;
  private gainNode: GainNode | null = null;

  private state: PlaybackState = "IDLE";
  private activeRequestId: string | null = null;
  private activeSessionId: string | null = null;
  private activeResponseGeneration: number | null = null;
  private cancelledGenerationFloor: number = -1;
  private cancelledRequestIds: Set<string> = new Set();
  private cancelledRequestHashes: Set<number> = new Set();
  private seenStreamHashes: Set<number> = new Set();
  private activeRequestHash: number | null = null;
  private lastStoppedAckKey: string | null = null;

  private chunkQueue: QueuedChunk[] = [];
  private isProcessingQueue: boolean = false;
  private activeSourceNodes: AudioBufferSourceNode[] = [];
  private nextPlayTime: number = 0;

  private stateListeners: Set<PlaybackStateListener> = new Set();
  private telemetryListeners: Set<PlaybackTelemetryListener> = new Set();

  private telemetryInterval: any = null;
  private smoothedLevel: number = 0;

  private constructor() {}

  public static getInstance(): AudioPlaybackManager {
    if (!AudioPlaybackManager.instance) {
      AudioPlaybackManager.instance = new AudioPlaybackManager();
    }
    return AudioPlaybackManager.instance;
  }

  public setSessionId(sessionId: string | null): void {
    this.activeSessionId = sessionId || null;
  }

  public resetForReconnect(): void {
    // Do not auto-replay old audio across WebSocket disconnect / backend restart
    this.cancelledGenerationFloor = -1;
    this.cancelledRequestIds.clear();
    this.cancelledRequestHashes.clear();
    this.lastStoppedAckKey = null;
    this.stopPlayback("IDLE");
  }

  private isRequestOrGenerationCancelled(
    requestId: string,
    responseGeneration?: number | null
  ): boolean {
    if (
      responseGeneration !== undefined &&
      responseGeneration !== null &&
      responseGeneration <= this.cancelledGenerationFloor
    ) {
      return true;
    }
    if (!requestId) return false;
    if (this.cancelledRequestIds.has(requestId)) return true;
    for (const prefix of this.cancelledRequestIds) {
      if (requestId.startsWith(`${prefix}-`) || prefix.startsWith(`${requestId}-`)) {
        return true;
      }
    }
    if (this.cancelledRequestHashes.has(hashStringToUint32(requestId))) {
      return true;
    }
    return false;
  }

  public getState(): PlaybackState {
    return this.state;
  }

  public isSpeaking(): boolean {
    return this.state === "PLAYING";
  }

  public getActiveRequestId(): string | null {
    return this.activeRequestId;
  }

  public subscribeState(listener: PlaybackStateListener): () => void {
    this.stateListeners.add(listener);
    listener(this.state, this.activeRequestId || undefined);
    return () => {
      this.stateListeners.delete(listener);
    };
  }

  public subscribeTelemetry(listener: PlaybackTelemetryListener): () => void {
    this.telemetryListeners.add(listener);
    return () => {
      this.telemetryListeners.delete(listener);
    };
  }

  private setState(state: PlaybackState, requestId?: string): void {
    this.state = state;
    this.stateListeners.forEach((fn) => {
      try {
        fn(state, requestId || this.activeRequestId || undefined);
      } catch (err) {
        console.error("[AudioPlaybackManager] State listener error:", err);
      }
    });
  }

  /**
   * Initializes or returns the active AudioContext and playback nodes.
   */
  private getOrCreateContext(): AudioContext {
    if (!this.audioContext || this.audioContext.state === "closed") {
      const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
      this.audioContext = new AudioCtx({ latencyHint: "interactive" });

      this.analyserNode = this.audioContext.createAnalyser();
      this.analyserNode.fftSize = 256;
      this.analyserNode.smoothingTimeConstant = 0.25;

      this.gainNode = this.audioContext.createGain();
      this.gainNode.gain.value = 1.0;

      // Pipeline: SourceNode -> AnalyserNode -> GainNode -> Destination
      this.analyserNode.connect(this.gainNode);
      this.gainNode.connect(this.audioContext.destination);
    }

    if (this.audioContext.state === "suspended") {
      this.audioContext.resume().catch((e) => {
        console.warn("[AudioPlaybackManager] AudioContext resume failed:", e);
      });
    }

    return this.audioContext;
  }

  /**
   * Handles user gesture to unlock Web Audio playback.
   */
  public async unlockAudio(): Promise<boolean> {
    try {
      const ctx = this.getOrCreateContext();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }
      return ctx.state === "running";
    } catch (err) {
      console.warn("[AudioPlaybackManager] Failed unlocking audio context:", err);
      return false;
    }
  }

  /**
   * Called when backend signals start of a new TTS stream.
   */
  public onTtsStart(
    requestId: string,
    _sampleRate: number = 24000,
    _channels: number = 1,
    meta?: { sessionId?: string; turnId?: string; responseGeneration?: number | null }
  ): void {
    const respGen = meta?.responseGeneration ?? null;
    if (this.isRequestOrGenerationCancelled(requestId, respGen)) {
      return;
    }

    // If another playback is active, stop it cleanly before starting next stream
    if (this.state === "PLAYING" || this.state === "BUFFERING") {
      this.stopPlayback("INTERRUPTED");
    }

    if (this.gainNode) {
      try {
        this.gainNode.gain.value = 1.0;
      } catch {}
    }

    this.activeRequestId = requestId;
    this.activeResponseGeneration = respGen;
    this.lastStoppedAckKey = null;
    this.activeRequestHash = requestId ? hashStringToUint32(requestId) : null;
    if (requestId) {
      this.cancelledRequestHashes.delete(hashStringToUint32(requestId));
    }
    this.seenStreamHashes.clear();
    this.chunkQueue = [];
    this.activeSourceNodes = [];
    this.nextPlayTime = 0;
    this.setState("BUFFERING", requestId);
  }

  /**
   * Ingests a raw binary SAM2 chunk received over WebSocket.
   */
  public handleBinaryChunk(buffer: ArrayBuffer): void {
    const packet = unpackAudioOutputChunk(buffer);
    if (!packet) {
      console.warn("[AudioPlaybackManager] Received invalid SAM2 audio output packet.");
      return;
    }

    const { header, pcm } = packet;
    if (!this.activeRequestId) {
      return;
    }
    if (
      this.activeResponseGeneration !== null &&
      this.activeResponseGeneration <= this.cancelledGenerationFloor
    ) {
      return;
    }
    if (header.requestIdHash && this.cancelledRequestHashes.has(header.requestIdHash)) {
      return;
    }
    if (header.requestIdHash) {
      this.seenStreamHashes.add(header.requestIdHash);
    }

    this.chunkQueue.push({
      chunkIndex: header.chunkIndex,
      isLast: header.isLastChunk,
      sampleRate: header.sampleRate,
      channels: header.channels,
      pcm,
      encoding: header.encoding,
    });

    this.processQueue();
  }

  /**
   * Called when backend signals all chunks for this TTS stream have been sent.
   */
  public onTtsEnd(requestId: string): void {
    if (this.activeRequestId !== requestId) return;
    // Mark last item if not already marked
    if (this.chunkQueue.length > 0) {
      this.chunkQueue[this.chunkQueue.length - 1].isLast = true;
    }
    this.processQueue();
  }

  /**
   * Processes the audio chunk queue sequentially through the Web Audio pipeline.
   */
  private async processQueue(): Promise<void> {
    if (this.isProcessingQueue || this.chunkQueue.length === 0) return;
    this.isProcessingQueue = true;

    try {
      const ctx = this.getOrCreateContext();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }

      while (this.chunkQueue.length > 0) {
        const chunk = this.chunkQueue.shift();
        if (!chunk) break;

        const { sampleRate, channels, pcm, encoding, isLast } = chunk;

        // Convert PCM to Float32 audio buffer
        let float32Data: Float32Array;
        if (encoding === AudioEncoding.PCM_S16LE) {
          const int16 = pcm as Int16Array;
          float32Data = new Float32Array(int16.length);
          for (let i = 0; i < int16.length; i++) {
            float32Data[i] = int16[i] / 32768.0;
          }
        } else {
          float32Data = pcm as Float32Array;
        }

        const numFrames = Math.floor(float32Data.length / channels);
        if (numFrames <= 0) continue;

        const audioBuffer = ctx.createBuffer(channels, numFrames, sampleRate);
        if (channels === 1) {
          audioBuffer.getChannelData(0).set(float32Data);
        } else {
          // Deinterleave channels
          for (let ch = 0; ch < channels; ch++) {
            const chData = audioBuffer.getChannelData(ch);
            for (let i = 0; i < numFrames; i++) {
              chData[i] = float32Data[i * channels + ch];
            }
          }
        }

        const sourceNode = ctx.createBufferSource();
        sourceNode.buffer = audioBuffer;
        if (this.analyserNode) {
          sourceNode.connect(this.analyserNode);
        } else {
          sourceNode.connect(ctx.destination);
        }

        const now = ctx.currentTime;
        const startTime = Math.max(now, this.nextPlayTime);
        sourceNode.start(startTime);
        this.nextPlayTime = startTime + audioBuffer.duration;
        this.activeSourceNodes.push(sourceNode);

        if (this.state !== "PLAYING") {
          this.setState("PLAYING", this.activeRequestId || undefined);
          this.startTelemetryAnalysis();

          // Notify backend that playback started
          if (this.activeRequestId) {
            webSocketService.sendMessage({
              type: "PLAYBACK_STARTED",
              request_id: this.activeRequestId,
              ...(this.activeSessionId ? { session_id: this.activeSessionId } : {}),
              ...(this.activeResponseGeneration !== null
                ? { response_generation: this.activeResponseGeneration }
                : {}),
            });
          }
        }

        if (isLast) {
          sourceNode.onended = () => {
            const idx = this.activeSourceNodes.indexOf(sourceNode);
            if (idx !== -1) this.activeSourceNodes.splice(idx, 1);

            if (this.activeSourceNodes.length === 0 && this.chunkQueue.length === 0) {
              this.handlePlaybackComplete();
            }
          };
        } else {
          sourceNode.onended = () => {
            const idx = this.activeSourceNodes.indexOf(sourceNode);
            if (idx !== -1) this.activeSourceNodes.splice(idx, 1);
          };
        }
      }
    } catch (err) {
      console.error("[AudioPlaybackManager] Queue processing error:", err);
      this.stopPlayback("ERROR");
    } finally {
      this.isProcessingQueue = false;
    }
  }

  /**
   * Called when all buffered audio finishes playing.
   */
  private handlePlaybackComplete(): void {
    const reqId = this.activeRequestId;
    const respGen = this.activeResponseGeneration;
    this.stopTelemetryAnalysis();
    this.setState("COMPLETED", reqId || undefined);
    this.activeRequestId = null;
    this.activeRequestHash = null;
    this.activeResponseGeneration = null;

    if (reqId) {
      webSocketService.sendMessage({
        type: "PLAYBACK_COMPLETED",
        request_id: reqId,
        ...(this.activeSessionId ? { session_id: this.activeSessionId } : {}),
        ...(respGen !== null ? { response_generation: respGen } : {}),
      });
    }

    setTimeout(() => {
      if (this.state === "COMPLETED") {
        this.setState("IDLE");
      }
    }, 100);
  }

  /**
   * Real-time audio waveform analysis of assistant's actual spoken output (25Hz).
   */
  private startTelemetryAnalysis(): void {
    if (this.telemetryInterval) {
      clearInterval(this.telemetryInterval);
    }

    const dataArray = new Uint8Array(128);

    this.telemetryInterval = setInterval(() => {
      if (this.state !== "PLAYING" || !this.analyserNode) {
        this.stopTelemetryAnalysis();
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
      const instantLevel = Math.min(1.0, rms * 4.2);
      this.smoothedLevel = this.smoothedLevel * 0.65 + instantLevel * 0.35;

      const telemetry: PlaybackTelemetry = {
        rms: Number(rms.toFixed(4)),
        peak: Number(peak.toFixed(4)),
        normalizedLevel: Number(this.smoothedLevel.toFixed(3)),
        isSpeaking: true,
      };

      this.telemetryListeners.forEach((fn) => {
        try {
          fn(telemetry);
        } catch (err) {
          console.error("[AudioPlaybackManager] Telemetry listener error:", err);
        }
      });
    }, 40);
  }

  private stopTelemetryAnalysis(): void {
    if (this.telemetryInterval) {
      clearInterval(this.telemetryInterval);
      this.telemetryInterval = null;
    }
    this.smoothedLevel = 0;
    this.telemetryListeners.forEach((fn) =>
      fn({ rms: 0, peak: 0, normalizedLevel: 0, isSpeaking: false })
    );
  }

  /**
   * Immediately halts active playback and flushes queue (used on user barge-in).
   */
  public stopPlayback(
    reason: "INTERRUPTED" | "ERROR" | "IDLE" = "INTERRUPTED",
    requestId?: string,
    meta?: { sessionId?: string; turnId?: string; responseGeneration?: number | null }
  ): void {
    const incomingGen = meta?.responseGeneration ?? null;
    if (
      incomingGen !== null &&
      this.activeResponseGeneration !== null &&
      incomingGen < this.activeResponseGeneration
    ) {
      return;
    }

    const t0 = typeof performance !== "undefined" ? performance.now() : Date.now();
    const reqId = this.activeRequestId;
    const hadActiveAudio = Boolean(
      reqId ||
      this.state === "PLAYING" ||
      this.state === "BUFFERING" ||
      this.activeSourceNodes.length > 0 ||
      this.chunkQueue.length > 0
    );
    const respGen = incomingGen ?? this.activeResponseGeneration ?? null;
    const cancelledId = requestId || reqId;
    const prevCancelledFloor = this.cancelledGenerationFloor;

    if (respGen !== null && respGen > this.cancelledGenerationFloor) {
      this.cancelledGenerationFloor = respGen;
    }
    if (cancelledId) {
      this.cancelledRequestIds.add(cancelledId);
      if (this.cancelledRequestIds.size > 64) {
        const oldest = this.cancelledRequestIds.values().next().value;
        if (oldest !== undefined) this.cancelledRequestIds.delete(oldest);
      }
      this.cancelledRequestHashes.add(hashStringToUint32(cancelledId));
    }

    const prefixMatch =
      !requestId ||
      !reqId ||
      requestId === reqId ||
      reqId.startsWith(`${requestId}-`) ||
      requestId.startsWith(`${reqId}-`) ||
      (respGen !== null &&
        this.activeResponseGeneration !== null &&
        respGen >= this.activeResponseGeneration);

    if (prefixMatch) {
      for (const h of this.seenStreamHashes) {
        this.cancelledRequestHashes.add(h);
      }
      if (this.activeRequestHash !== null) {
        this.cancelledRequestHashes.add(this.activeRequestHash);
      }
      this.seenStreamHashes.clear();
    }

    // Silence output gain immediately before tearing down active Web Audio source nodes
    if (this.gainNode) {
      try {
        this.gainNode.gain.value = 0;
      } catch {}
    }

    // Stop active audio sources immediately
    for (const source of this.activeSourceNodes) {
      try {
        source.onended = null;
        source.stop(0);
        source.disconnect();
      } catch {}
    }
    this.activeSourceNodes = [];
    this.chunkQueue = [];
    this.nextPlayTime = 0;
    this.stopTelemetryAnalysis();

    const stopLatencyMs = Math.max(
      0,
      Number(((typeof performance !== "undefined" ? performance.now() : Date.now()) - t0).toFixed(2))
    );

    if (reason === "INTERRUPTED") {
      this.setState("INTERRUPTED", reqId || undefined);
      const effSess = meta?.sessionId || this.activeSessionId;
      if (reqId) {
        webSocketService.sendMessage({
          type: "PLAYBACK_INTERRUPTED",
          request_id: reqId,
          ...(effSess ? { session_id: effSess } : {}),
          ...(respGen !== null ? { response_generation: respGen } : {}),
        });
      }
      const ackReqId = cancelledId || reqId || "STOP";
      const stopAckKey = `${ackReqId}:${respGen ?? "none"}`;
      const isDuplicateOrEmptyStop =
        !hadActiveAudio &&
        (
          this.lastStoppedAckKey === stopAckKey ||
          ((!cancelledId || ackReqId === "STOP") && respGen === null) ||
          (respGen !== null && respGen <= prevCancelledFloor)
        );
      if (!isDuplicateOrEmptyStop) {
        this.lastStoppedAckKey = stopAckKey;
        webSocketService.sendMessage({
          type: "PLAYBACK_STOPPED_ACK",
          request_id: ackReqId,
          ...(effSess ? { session_id: effSess } : {}),
          ...(respGen !== null ? { response_generation: respGen } : {}),
          latency_ms: stopLatencyMs,
        });
      }
    } else {
      this.setState(reason, reqId || undefined);
    }

    this.activeRequestId = null;
    this.activeRequestHash = null;
    this.activeResponseGeneration = null;
  }

  public cleanup(): void {
    this.stopPlayback("IDLE");
    if (this.audioContext && this.audioContext.state !== "closed") {
      this.audioContext.close().catch(() => {});
      this.audioContext = null;
    }
  }
}

export const audioPlaybackManager = AudioPlaybackManager.getInstance();
