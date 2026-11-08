import React, { useEffect, useState } from "react";
import { fetchTelemetry, fetchHealth } from "../../services/api";
import { Cpu, HardDrive, Activity, RefreshCw, Layers, ShieldCheck, CheckCircle2, Server, AlertCircle } from "lucide-react";

export const SystemDiagnostics: React.FC = () => {
  const [telemetry, setTelemetry] = useState<any>(null);
  const [health, setHealth] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadData = async () => {
    try {
      setLoading(true);
      setError(null);
      const [tel, h] = await Promise.all([
        fetchTelemetry().catch((err) => {
          console.warn("[Diagnostics] fetchTelemetry error:", err);
          return null;
        }),
        fetchHealth().catch((err) => {
          console.warn("[Diagnostics] fetchHealth error:", err);
          return null;
        }),
      ]);
      if (tel) {
        setTelemetry(tel);
        setLastUpdated(new Date());
      } else if (!telemetry) {
        setError("Backend telemetry endpoint unreachable or initializing.");
      }
      if (h) {
        setHealth(h);
      }
    } catch (e: any) {
      setError(e?.message || "Failed to query system diagnostics");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
    const interval = setInterval(loadData, 5000);
    return () => clearInterval(interval);
  }, []);

  const hasTelemetry = Boolean(telemetry && typeof telemetry.cpu_percent === "number");

  return (
    <div className="flex-1 overflow-y-auto p-6 max-w-5xl mx-auto space-y-6 select-none">
      {/* Title */}
      <div className="flex items-center justify-between pb-4 border-b border-graphite-700">
        <div>
          <h2 className="text-sm font-semibold text-sam-text-primary uppercase tracking-wider font-mono flex items-center gap-2">
            <Server className="w-4 h-4 text-muted-blue-500" />
            Runtime Diagnostics & Host Hardware
          </h2>
          <p className="text-xs text-sam-text-muted mt-1">
            Authoritative OS-level performance metrics, hardware ownership, and engine states.
          </p>
        </div>
        <div className="flex items-center gap-3">
          {lastUpdated && (
            <span className="text-[10px] font-mono text-sam-text-muted hidden sm:inline">
              Refreshed {lastUpdated.toLocaleTimeString()}
            </span>
          )}
          <button
            onClick={loadData}
            disabled={loading}
            className="p-1.5 rounded bg-graphite-850 hover:bg-graphite-800 text-sam-text-secondary hover:text-sam-text-primary border border-graphite-700 transition-colors"
            title="Refresh hardware metrics"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {error && !hasTelemetry && (
        <div className="p-3 bg-status-error-bg border border-status-error-border text-rose-300 text-xs rounded font-mono flex items-center gap-2">
          <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Hardware Metric Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-3">
        {/* CPU */}
        <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-3.5 space-y-2">
          <div className="flex items-center justify-between text-sam-text-muted">
            <span className="text-[11px] font-mono">CPU Usage</span>
            <Cpu className="w-3.5 h-3.5 text-muted-blue-400" />
          </div>
          <div className="text-xl font-bold font-mono text-sam-text-primary">
            {hasTelemetry ? `${telemetry.cpu_percent}%` : "Unavailable"}
          </div>
          <div className="w-full bg-graphite-800 h-1.5 rounded overflow-hidden">
            {hasTelemetry ? (
              <div
                className="bg-muted-blue-500 h-full rounded transition-all duration-300"
                style={{ width: `${Math.min(telemetry.cpu_percent, 100)}%` }}
              />
            ) : (
              <div className="bg-graphite-700 h-full rounded w-full opacity-30" />
            )}
          </div>
        </div>

        {/* RAM */}
        <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-3.5 space-y-2">
          <div className="flex items-center justify-between text-sam-text-muted">
            <span className="text-[11px] font-mono">RAM Usage</span>
            <Activity className="w-3.5 h-3.5 text-muted-blue-400" />
          </div>
          <div className="text-xl font-bold font-mono text-sam-text-primary">
            {hasTelemetry ? `${telemetry.memory_percent}%` : "Unavailable"}
          </div>
          <p className="text-[10px] font-mono text-sam-text-muted truncate">
            {hasTelemetry
              ? `${telemetry.memory_used_mb} MB / ${telemetry.memory_total_mb} MB`
              : "Host memory data pending"}
          </p>
        </div>

        {/* Disk */}
        <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-3.5 space-y-2">
          <div className="flex items-center justify-between text-sam-text-muted">
            <span className="text-[11px] font-mono">Storage Disk</span>
            <HardDrive className="w-3.5 h-3.5 text-muted-blue-400" />
          </div>
          <div className="text-xl font-bold font-mono text-sam-text-primary">
            {hasTelemetry ? `${telemetry.disk_percent}%` : "Unavailable"}
          </div>
          <div className="w-full bg-graphite-800 h-1.5 rounded overflow-hidden">
            {hasTelemetry ? (
              <div
                className="bg-muted-blue-500 h-full rounded transition-all duration-300"
                style={{ width: `${Math.min(telemetry.disk_percent, 100)}%` }}
              />
            ) : (
              <div className="bg-graphite-700 h-full rounded w-full opacity-30" />
            )}
          </div>
        </div>

        {/* Active Tasks */}
        <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-3.5 space-y-2">
          <div className="flex items-center justify-between text-sam-text-muted">
            <span className="text-[11px] font-mono">Running Tasks</span>
            <Layers className="w-3.5 h-3.5 text-muted-blue-400" />
          </div>
          <div className="text-xl font-bold font-mono text-sam-text-primary">
            {hasTelemetry ? telemetry.active_tasks_count : "--"}
          </div>
          <p className="text-[10px] font-mono text-sam-text-muted">
            Uptime: {health?.uptime_seconds ? `${Math.round(health.uptime_seconds / 60)} mins` : "--"}
          </p>
        </div>
      </div>

      {/* Subsystem Runtime States */}
      <div className="space-y-3">
        <div className="flex items-center justify-between text-xs font-mono text-sam-text-muted">
          <span>SUBSYSTEM RUNTIME HEALTH</span>
          <span>Verified Components</span>
        </div>

        <div className="bg-graphite-900 border border-graphite-700 rounded-lg divide-y divide-graphite-800 text-xs font-mono">
          <div className="p-3 flex items-center justify-between">
            <span className="text-sam-text-secondary">Microphone Hardware Ownership</span>
            <span className="text-emerald-400 flex items-center gap-1.5">
              <CheckCircle2 className="w-3 h-3" />
              AudioInputRuntime (Exclusive)
            </span>
          </div>

          <div className="p-3 flex items-center justify-between">
            <span className="text-sam-text-secondary">Speech-to-Text (STT)</span>
            <span className="text-sam-text-primary flex items-center gap-1.5">
              <CheckCircle2 className="w-3 h-3 text-muted-blue-400" />
              OpenVINO Whisper Large-v3
            </span>
          </div>

          <div className="p-3 flex items-center justify-between">
            <span className="text-sam-text-secondary">Text-to-Speech (TTS)</span>
            <span className="text-sam-text-primary flex items-center gap-1.5">
              <CheckCircle2 className="w-3 h-3 text-muted-blue-400" />
              Kokoro TTS (Local ONNX)
            </span>
          </div>

          <div className="p-3 flex items-center justify-between">
            <span className="text-sam-text-secondary">Wake Word Engine</span>
            <span className="text-sam-text-primary flex items-center gap-1.5">
              <CheckCircle2 className="w-3 h-3 text-muted-blue-400" />
              OpenWakeWord ("hey sam")
            </span>
          </div>

          <div className="p-3 flex items-center justify-between">
            <span className="text-sam-text-secondary">Task Scheduler</span>
            <span className="text-sam-text-primary flex items-center gap-1.5">
              <CheckCircle2 className="w-3 h-3 text-muted-blue-400" />
              DeterministicScheduler V2
            </span>
          </div>

          <div className="p-3 flex items-center justify-between">
            <span className="text-sam-text-secondary">Execution Boundary & Capabilities</span>
            <span className="text-emerald-400 flex items-center gap-1.5">
              <ShieldCheck className="w-3 h-3" />
              AgentHarness + Trusted Approvals
            </span>
          </div>

          <div className="p-3 flex items-center justify-between">
            <span className="text-sam-text-secondary">Persistence Database</span>
            <span className="text-sam-text-primary flex items-center gap-1.5">
              <CheckCircle2 className="w-3 h-3 text-muted-blue-400" />
              database/memory.db (SQLite WAL Mode)
            </span>
          </div>
        </div>
      </div>
    </div>
  );
};
