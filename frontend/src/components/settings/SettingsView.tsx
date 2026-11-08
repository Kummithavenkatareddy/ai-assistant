import React, { useState, useEffect, useCallback } from "react";
import { fetchSettings, updateSettings } from "../../services/api";
import { Settings, Save, RefreshCw, CheckCircle2, AlertCircle, Volume2, Mic, Bot } from "lucide-react";

export const SettingsView: React.FC = () => {
  const [settings, setSettings] = useState<Record<string, any>>({});
  const [loading, setLoading] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);
  const [message, setMessage] = useState<{ text: string; type: "success" | "error" } | null>(null);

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

  useEffect(() => {
    loadSettings();
  }, [loadSettings]);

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
              <label className="text-sam-text-muted block mb-1">Audio Device Policy</label>
              <div className="p-2 bg-graphite-950 border border-graphite-750 rounded text-sam-text-secondary text-[11px]">
                AudioInputRuntime (Hardware Exclusive)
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
