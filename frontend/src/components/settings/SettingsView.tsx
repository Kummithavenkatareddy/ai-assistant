import React, { useState, useEffect, useCallback } from "react";
import { fetchSettings, updateSettings, fetchMicrophoneStatus } from "../../services/api";
import {
  audioInputManager,
  AudioCaptureDiagnostics,
  AudioInputError,
  AudioInputLifecycleState,
  AudioInputTelemetry,
  AudioSignalDiagnostics,
  isBrowserAudioDeviceAlias,
  isVirtualAudioDeviceLabel,
} from "../../services/audio/AudioInputManager";
import { Settings, Save, RefreshCw, CheckCircle2, AlertCircle, Volume2, Mic, Bot } from "lucide-react";

export const SettingsView: React.FC = () => {
  const [settings, setSettings] = useState<Record<string, any>>({});
  const [loading, setLoading] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);
  const [message, setMessage] = useState<{ text: string; type: "success" | "error" } | null>(null);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState<string>(() => audioInputManager.getSelectedDeviceId());
  const [micLifecycle, setMicLifecycle] = useState<AudioInputLifecycleState>(() => audioInputManager.getState());
  const [micError, setMicError] = useState<AudioInputError>(() => audioInputManager.getError());
  const [micTelemetry, setMicTelemetry] = useState<AudioInputTelemetry>({
    rms: 0,
    peak: 0,
    normalizedLevel: 0,
    isSpeech: false,
  });
  const [captureDiag, setCaptureDiag] = useState<AudioCaptureDiagnostics>(() => audioInputManager.getCaptureDiagnostics());
  const [signalDiag, setSignalDiag] = useState<AudioSignalDiagnostics | null>(() => audioInputManager.getSignalDiagnostics());
  const [backendMicDevice, setBackendMicDevice] = useState<string>("");

  const loadSettings = useCallback(async () => {
    try {
      const res = await fetchSettings();
      setSettings(res.settings || {});
      setMessage(null);
    } catch (err: any) {
      setMessage({ text: err?.message || "Failed to load settings", type: "error" });
    } finally {
      setLoading(false);
    }
  }, []);

  const refreshAudioHardware = useCallback(async () => {
    const devs = await audioInputManager.enumerateDevices();
    setDevices(devs);
    setSelectedDeviceId(audioInputManager.getSelectedDeviceId());
    setCaptureDiag(audioInputManager.getCaptureDiagnostics());
    setSignalDiag(audioInputManager.getSignalDiagnostics());
    try {
      const st = await fetchMicrophoneStatus();
      setBackendMicDevice(st?.device_name || "");
    } catch {
      // Ignore if backend is offline
    }
  }, []);

  useEffect(() => {
    loadSettings();
    refreshAudioHardware();
    const unsubState = audioInputManager.subscribeState((st, err) => {
      setMicLifecycle(st);
      setMicError(err);
      setCaptureDiag(audioInputManager.getCaptureDiagnostics());
    });
    const unsubTel = audioInputManager.subscribeTelemetry((t) => {
      setMicTelemetry(t);
      setSignalDiag(audioInputManager.getSignalDiagnostics());
      setCaptureDiag(audioInputManager.getCaptureDiagnostics());
    });
    return () => {
      unsubState();
      unsubTel();
    };
  }, [loadSettings, refreshAudioHardware]);

  const handleSave = async () => {
    setSaving(true);
    setMessage(null);
    try {
      const res = await updateSettings({
        voice_provider: settings.voice_provider,
        llm_provider: settings.llm_provider,
        selected_model: settings.selected_model,
        tts_speed: parseFloat(settings.tts_speed) || 1.0,
        tts_voice: settings.tts_voice,
        conversation_timeout: parseFloat(settings.conversation_timeout) || 10.0,
        wake_threshold: parseFloat(settings.wake_threshold) || 0.5,
        wake_response_text: settings.wake_response_text || "Yes?",
        wake_response_enabled: Boolean(settings.wake_response_enabled),
      });
      setSettings(res.settings || {});
      setMessage({ text: "Configuration updated and persisted successfully.", type: "success" });
    } catch (err: any) {
      setMessage({ text: err?.message || "Failed to save configuration", type: "error" });
    } finally {
      setSaving(false);
    }
  };

  const handleChange = (key: string, value: any) => {
    setSettings((prev) => ({ ...prev, [key]: value }));
  };

  return (
    <div className="flex-1 overflow-y-auto p-6 max-w-4xl mx-auto space-y-6 select-none">
      {/* Title & Save Bar */}
      <div className="flex items-center justify-between border-b border-graphite-700 pb-4">
        <div>
          <h2 className="text-sm font-semibold text-sam-text-primary uppercase tracking-wider font-mono flex items-center gap-2">
            <Settings className="w-4 h-4 text-muted-blue-500" />
            System Configuration
          </h2>
          <p className="text-xs text-sam-text-muted mt-1">
            Validated by Python ConfigManager and persisted to disk.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => {
              setLoading(true);
              loadSettings();
            }}
            className="p-1.5 rounded bg-graphite-850 hover:bg-graphite-800 text-sam-text-secondary hover:text-sam-text-primary border border-graphite-700 transition-colors"
            title="Reload configuration"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
          <button
            onClick={handleSave}
            disabled={saving}
            className="px-3 py-1.5 rounded bg-muted-blue-600 hover:bg-muted-blue-500 text-white text-xs font-mono font-medium flex items-center gap-1.5 transition-colors disabled:opacity-50"
          >
            <Save className="w-3.5 h-3.5" />
            <span>{saving ? "Saving..." : "Save Settings"}</span>
          </button>
        </div>
      </div>

      {message && (
        <div
          className={`p-3 border rounded text-xs font-mono flex items-center gap-2 ${
            message.type === "success"
              ? "bg-status-success-bg border-status-success-border text-emerald-300"
              : "bg-status-error-bg border-status-error-border text-rose-300"
          }`}
        >
          {message.type === "success" ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
          ) : (
            <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
          )}
          <span>{message.text}</span>
        </div>
      )}

      {/* Configuration Sections */}
      <div className="space-y-4">
        {/* Voice & Audio */}
        <div className="p-4 bg-graphite-900 border border-graphite-700 rounded-lg space-y-3">
          <div className="flex items-center gap-2 text-xs font-mono font-bold text-sam-text-primary border-b border-graphite-800 pb-2">
            <Volume2 className="w-4 h-4 text-muted-blue-500" />
            <span>Voice & Audio Hardware</span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs font-mono">
            <div>
              <label className="text-sam-text-muted block mb-1">Voice Provider</label>
              <select
                value={settings.voice_provider || "kokoro"}
                onChange={(e) => handleChange("voice_provider", e.target.value)}
                className="w-full bg-graphite-950 border border-graphite-700 rounded p-2 text-sam-text-primary focus:border-muted-blue-500 outline-none"
              >
                <option value="kokoro">Kokoro TTS (Local ONNX)</option>
                <option value="cloud">Cloud Voice Provider</option>
                <option value="sarvam">Sarvam AI</option>
              </select>
            </div>

            <div>
              <label className="text-sam-text-muted block mb-1">TTS Voice Model</label>
              <input
                type="text"
                value={settings.tts_voice || "af_heart"}
                onChange={(e) => handleChange("tts_voice", e.target.value)}
                className="w-full bg-graphite-950 border border-graphite-700 rounded p-2 text-sam-text-primary focus:border-muted-blue-500 outline-none"
              />
            </div>

            <div>
              <label className="text-sam-text-muted block mb-1">Speech Speed Ratio ({settings.tts_speed || 1.0}x)</label>
              <input
                type="range"
                min="0.5"
                max="2.0"
                step="0.1"
                value={settings.tts_speed || 1.0}
                onChange={(e) => handleChange("tts_speed", parseFloat(e.target.value))}
                className="w-full accent-muted-blue-500"
              />
            </div>

            <div>
              <label className="text-sam-text-muted block mb-1">Microphone Device Selection</label>
              <div className="flex items-center gap-2">
                <select
                  value={selectedDeviceId}
                  onChange={async (e) => {
                    const nextId = e.target.value;
                    setSelectedDeviceId(nextId);
                    await audioInputManager.selectDevice(nextId);
                    await refreshAudioHardware();
                  }}
                  aria-label="Microphone Device Selection"
                  className="flex-1 bg-graphite-950 border border-graphite-700 rounded p-2 text-sam-text-primary focus:border-muted-blue-500 outline-none"
                >
                  <option value="">Auto (Prefer Physical Microphone)</option>
                  {devices.map((d, idx) => {
                    const label = d.label || `Microphone ${idx + 1}`;
                    const virt = isVirtualAudioDeviceLabel(label) ? " [Virtual]" : "";
                    const alias = isBrowserAudioDeviceAlias(d.deviceId, label) ? " [OS Alias]" : "";
                    return (
                      <option key={d.deviceId || idx} value={d.deviceId}>
                        {label}{virt}{alias}
                      </option>
                    );
                  })}
                </select>
                <button
                  type="button"
                  onClick={refreshAudioHardware}
                  className="p-2 rounded bg-graphite-850 hover:bg-graphite-800 border border-graphite-700 text-sam-text-secondary"
                  title="Refresh microphone devices"
                >
                  <RefreshCw className="w-3.5 h-3.5" />
                </button>
              </div>
              <div className="mt-2 p-2 bg-graphite-950 border border-graphite-800 rounded space-y-1.5 text-[11px]">
                <div className="flex items-center justify-between text-sam-text-secondary">
                  <span>Active Capture ({captureDiag.selectionPolicy}):</span>
                  <span className={captureDiag.isVirtualDevice ? "text-amber-300" : "text-emerald-300"}>
                    {captureDiag.deviceLabel || backendMicDevice || "Not capturing yet"}
                  </span>
                </div>
                <div className="flex items-center justify-between text-sam-text-muted">
                  <span>Stream Format:</span>
                  <span>
                    {captureDiag.trackSampleRate || captureDiag.contextSampleRate || "—"} Hz ·{" "}
                    {captureDiag.trackChannelCount ?? "—"} ch · {captureDiag.trackReadyState} · gen#{captureDiag.captureGeneration}
                    {captureDiag.trackMuted ? " (MUTED BY OS)" : ""}
                  </span>
                </div>
                <div className="flex items-center justify-between text-sam-text-muted">
                  <span>Signal (PCM16 RMS / Peak):</span>
                  <span>
                    {(signalDiag?.pcmRms ?? micTelemetry.rms).toFixed(4)} / {(signalDiag?.pcmPeak ?? micTelemetry.peak).toFixed(4)}
                  </span>
                </div>
                <div className="w-full h-1.5 bg-graphite-850 rounded overflow-hidden">
                  <div
                    className={`h-full transition-all duration-75 ${micTelemetry.isSpeech ? "bg-emerald-400" : "bg-muted-blue-500"}`}
                    style={{ width: `${Math.min(100, Math.round((micTelemetry.normalizedLevel || 0) * 100))}%` }}
                  />
                </div>
                {(micError || captureDiag.isVirtualDevice || micLifecycle !== "LISTENING") && (
                  <div className="text-amber-300 flex items-center justify-between gap-2 pt-0.5">
                    <span>
                      {micError
                        ? `Mic error: ${micError} (${micLifecycle})`
                        : captureDiag.isVirtualDevice
                        ? captureDiag.explicitSelection
                          ? "Virtual microphone explicitly selected by user."
                          : "Virtual fallback microphone active — connect or select a physical microphone."
                        : `Microphone status: ${micLifecycle}`}
                    </span>
                    {micLifecycle !== "LISTENING" && (
                      <button
                        type="button"
                        onClick={async () => {
                          await audioInputManager.requestPermission();
                          await audioInputManager.startListening();
                          await refreshAudioHardware();
                        }}
                        className="px-2 py-0.5 rounded bg-muted-blue-600 text-white text-[10px]"
                      >
                        Enable Mic
                      </button>
                    )}
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>

        {/* Wake Word & Inactivity */}
        <div className="p-4 bg-graphite-900 border border-graphite-700 rounded-lg space-y-3">
          <div className="flex items-center gap-2 text-xs font-mono font-bold text-sam-text-primary border-b border-graphite-800 pb-2">
            <Mic className="w-4 h-4 text-muted-blue-500" />
            <span>Wake Word & Continuous Session</span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs font-mono">
            <div>
              <label className="text-sam-text-muted block mb-1">Wake Word Phrase</label>
              <input
                type="text"
                value={settings.wake_phrase || "hey sam"}
                disabled
                className="w-full bg-graphite-950 border border-graphite-800 rounded p-2 text-sam-text-muted cursor-not-allowed"
                title="Configured in OpenWakeWord model assets"
              />
            </div>

            <div>
              <label className="text-sam-text-muted block mb-1">Detection Sensitivity Threshold ({settings.wake_threshold || 0.5})</label>
              <input
                type="number"
                min="0.1"
                max="0.9"
                step="0.05"
                value={settings.wake_threshold || 0.5}
                onChange={(e) => handleChange("wake_threshold", e.target.value)}
                className="w-full bg-graphite-950 border border-graphite-700 rounded p-2 text-sam-text-primary focus:border-muted-blue-500 outline-none"
              />
            </div>

            <div>
              <label className="text-sam-text-muted block mb-1">Wake Response Text</label>
              <input
                type="text"
                value={settings.wake_response_text || "Yes?"}
                onChange={(e) => handleChange("wake_response_text", e.target.value)}
                className="w-full bg-graphite-950 border border-graphite-700 rounded p-2 text-sam-text-primary focus:border-muted-blue-500 outline-none"
              />
            </div>

            <div>
              <label className="text-sam-text-muted block mb-1">Conversation Mode Timeout (Seconds)</label>
              <input
                type="number"
                min="3"
                max="60"
                step="1"
                value={settings.conversation_timeout || 10}
                onChange={(e) => handleChange("conversation_timeout", e.target.value)}
                className="w-full bg-graphite-950 border border-graphite-700 rounded p-2 text-sam-text-primary focus:border-muted-blue-500 outline-none"
              />
            </div>
          </div>
        </div>

        {/* AI Model & Providers */}
        <div className="p-4 bg-graphite-900 border border-graphite-700 rounded-lg space-y-3">
          <div className="flex items-center gap-2 text-xs font-mono font-bold text-sam-text-primary border-b border-graphite-800 pb-2">
            <Bot className="w-4 h-4 text-muted-blue-500" />
            <span>AI Reasoning & Providers</span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs font-mono">
            <div>
              <label className="text-sam-text-muted block mb-1">Primary LLM Provider</label>
              <select
                value={settings.llm_provider || "gemini"}
                onChange={(e) => handleChange("llm_provider", e.target.value)}
                className="w-full bg-graphite-950 border border-graphite-700 rounded p-2 text-sam-text-primary focus:border-muted-blue-500 outline-none"
              >
                <option value="gemini">Google Gemini (ProviderGateway)</option>
                <option value="local">Local ONNX Model</option>
              </select>
            </div>

            <div>
              <label className="text-sam-text-muted block mb-1">Selected Model Identifier</label>
              <input
                type="text"
                value={settings.selected_model || "gemini-2.5-flash"}
                onChange={(e) => handleChange("selected_model", e.target.value)}
                className="w-full bg-graphite-950 border border-graphite-700 rounded p-2 text-sam-text-primary focus:border-muted-blue-500 outline-none"
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
