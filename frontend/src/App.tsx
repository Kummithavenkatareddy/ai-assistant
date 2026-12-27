import React, { useState, useCallback, useEffect } from "react";
import { Header } from "./components/common/Header";
import { AgentsView } from "./components/agents/AgentsView";
import { TaskList } from "./components/tasks/TaskList";
import { TaskDetailModal } from "./components/tasks/TaskDetailModal";
import { SystemDiagnostics } from "./components/diagnostics/SystemDiagnostics";
import { SettingsView } from "./components/settings/SettingsView";
import { useWebSocket } from "./hooks/useWebSocket";
import { PendingApproval } from "./types/approvals";
import { CanonicalTaskItem } from "./types/tasks";
import {
  ensureApiReady,
  fetchAgents,
  fetchHealth,
  fetchPendingApprovals,
  fetchPendingBrowserInteractions,
  fetchSafetyStatus,
  fetchSettings,
  fetchTasks,
  resetSafetyLatch,
  triggerEmergencyStop,
  AgentsPanelState,
} from "./services/api";
import {
  Activity,
  Bot,
  CheckCircle2,
  Clock,
  Cpu,
  ShieldAlert,
  ShieldCheck,
  WifiOff,
  XCircle,
} from "lucide-react";

/**
 * SAM Management & Monitoring Dashboard (Phase V3-C.1).
 *
 * Strict architectural separation:
 * - Floating dock = sole conversational interaction UI (text, voice, Permission Centre).
 * - React dashboard = management, monitoring, diagnostics, history, and settings ONLY.
 * - Zero chat composer, zero getUserMedia(), zero AudioContext, zero TTS playback ownership.
 */
export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<string>("OVERVIEW");
  const [pendingApprovals, setPendingApprovals] = useState<PendingApproval[]>([]);
  const [browserPendingCount, setBrowserPendingCount] = useState<number>(0);
  const [safetyState, setSafetyState] = useState<string>("normal");
  const [health, setHealth] = useState<any>(null);
  const [agentsData, setAgentsData] = useState<AgentsPanelState | null>(null);
  const [recentTasks, setRecentTasks] = useState<CanonicalTaskItem[]>([]);
  const [modelProfile, setModelProfile] = useState<string>("—");
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [taskRefreshTrigger, setTaskRefreshTrigger] = useState<number>(0);

  const { status: wsStatus, systemState } = useWebSocket();

  const refreshDashboard = useCallback(async () => {
    try {
      const [h, pending, browserPending, safetyRes, agentsRes, tasksRes, cfg] = await Promise.all([
        fetchHealth().catch(() => null),
        fetchPendingApprovals().catch(() => []),
        fetchPendingBrowserInteractions().catch(() => ({ interactions: [] })),
        fetchSafetyStatus().catch(() => null),
        fetchAgents().catch(() => null),
        fetchTasks(undefined, undefined, 12).catch(() => ({ tasks: [], total: 0 })),
        fetchSettings().catch(() => null),
      ]);
      if (h) setHealth(h);
      if (Array.isArray(pending)) setPendingApprovals(pending);
      if (Array.isArray(browserPending?.interactions)) {
        setBrowserPendingCount(browserPending.interactions.length);
      }
      if (safetyRes?.status?.state) setSafetyState(String(safetyRes.status.state));
      if (agentsRes) setAgentsData(agentsRes);
      if (Array.isArray(tasksRes?.tasks)) setRecentTasks(tasksRes.tasks);
      if (cfg && typeof cfg === "object") {
        const llmCfg = (cfg as any).settings?.llm || (cfg as any).llm || {};
        setModelProfile(
          String(llmCfg.model_profile || llmCfg.mode || (cfg as any).model_profile || "UNIFIED_MULTIMODAL")
        );
      }
    } catch {
      // Backend may be starting or unauthenticated
    }
  }, []);

  useEffect(() => {
    let active = true;
    async function boot() {
      await ensureApiReady();
      if (active) {
        await refreshDashboard();
      }
    }
    boot();
    const interval = setInterval(() => {
      if (wsStatus !== "AUTH_FAILED") {
        refreshDashboard();
      }
    }, 5000);
    return () => {
      active = false;
      clearInterval(interval);
    };
  }, [refreshDashboard, wsStatus]);

  const handleEmergencyStop = useCallback(async () => {
    try {
      const res = await triggerEmergencyStop("Emergency stop triggered from dashboard header");
      if (res?.state) setSafetyState(res.state);
    } catch {
      // Reconciled on next poll
    }
  }, []);

  const handleSafetyReset = useCallback(async () => {
    try {
      const res = await resetSafetyLatch("User clicked safety reset in dashboard header");
      if (res?.state) setSafetyState(res.state);
    } catch {
      // Ignore if rejected
    }
  }, []);

  const totalPending = pendingApprovals.length + browserPendingCount;
  const activeCount = recentTasks.filter((t) =>
    ["RUNNING", "EXECUTING", "PLANNING", "WAITING_FOR_USER"].includes(String(t.status || "").toUpperCase())
  ).length;
  const queuedCount = recentTasks.filter((t) => String(t.status || "").toUpperCase() === "QUEUED").length;

  return (
    <div className="min-h-screen bg-graphite-950 text-sam-text-primary flex flex-col font-sans">
      <Header
        status={wsStatus}
        systemState={systemState}
        activeTab={activeTab}
        setActiveTab={setActiveTab}
        pendingApprovalsCount={totalPending}
        safetyState={safetyState}
        onEmergencyStop={handleEmergencyStop}
        onSafetyReset={handleSafetyReset}
      />

      {wsStatus === "AUTH_FAILED" && (
        <div className="bg-rose-950/70 border-b border-rose-700/60 px-4 py-2.5 flex items-center gap-2 text-xs font-mono text-rose-200">
          <WifiOff className="w-4 h-4 shrink-0" />
          <span>
            Dashboard session is not authenticated. Open Dashboard from the SAM System Tray or Floating Dock to
            bootstrap securely (reconnect loop paused).
          </span>
        </div>
      )}

      {wsStatus === "OFFLINE" && (
        <div className="bg-amber-950/40 border-b border-amber-700/40 px-4 py-2 flex items-center gap-2 text-xs font-mono text-amber-200">
          <Clock className="w-3.5 h-3.5 shrink-0 animate-pulse" />
          <span>Connecting to SAM backend services… status may be stale.</span>
        </div>
      )}

      <main className="flex-1 overflow-auto p-5 max-w-7xl w-full mx-auto">
        {activeTab === "OVERVIEW" && (
          <div className="space-y-5">
            <div className="flex items-center justify-between">
              <div>
                <h1 className="text-lg font-semibold font-mono tracking-wide text-sam-text-primary">
                  SAM System Overview
                </h1>
                <p className="text-xs text-sam-text-muted mt-0.5">
                  Monitoring &amp; management dashboard. Use the Floating Dock for voice, text commands, and approvals.
                </p>
              </div>
              <button
                type="button"
                onClick={refreshDashboard}
                className="px-3 py-1.5 rounded bg-graphite-850 border border-graphite-700 text-xs font-mono text-sam-text-secondary hover:text-sam-text-primary hover:bg-graphite-800 transition-colors"
              >
                Refresh
              </button>
            </div>

            {/* Key Runtime Summary Cards */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
              <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-4">
                <div className="flex items-center justify-between text-[11px] font-mono text-sam-text-muted">
                  <span>BACKEND</span>
                  <Activity className="w-3.5 h-3.5 text-muted-blue-400" />
                </div>
                <div className="mt-2 text-lg font-semibold font-mono text-sam-text-primary">
                  {health?.execution_ready ? "READY" : wsStatus === "CONNECTED" ? "INITIALIZING" : wsStatus}
                </div>
                <div className="mt-1 text-[11px] font-mono text-sam-text-muted">
                  v{health?.version || "2.0.0"} · {health?.system_state || systemState}
                </div>
              </div>

              <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-4">
                <div className="flex items-center justify-between text-[11px] font-mono text-sam-text-muted">
                  <span>MODEL PROFILE</span>
                  <Cpu className="w-3.5 h-3.5 text-muted-blue-400" />
                </div>
                <div className="mt-2 text-sm font-semibold font-mono text-sam-text-primary truncate">
                  {modelProfile}
                </div>
                <div className="mt-1 text-[11px] font-mono text-sam-text-muted">
                  Local-first · Cloud vision disabled
                </div>
              </div>

              <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-4">
                <div className="flex items-center justify-between text-[11px] font-mono text-sam-text-muted">
                  <span>TASKS &amp; QUEUE</span>
                  <Bot className="w-3.5 h-3.5 text-muted-blue-400" />
                </div>
                <div className="mt-2 text-lg font-semibold font-mono text-sam-text-primary">
                  {activeCount} active · {queuedCount} queued
                </div>
                <div className="mt-1 text-[11px] font-mono text-sam-text-muted">
                  {recentTasks.length} recent tracked
                </div>
              </div>

              <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-4">
                <div className="flex items-center justify-between text-[11px] font-mono text-sam-text-muted">
                  <span>SAFETY &amp; PENDING</span>
                  {safetyState.toUpperCase() === "EMERGENCY_STOP_LATCHED" ? (
                    <ShieldAlert className="w-3.5 h-3.5 text-rose-400" />
                  ) : (
                    <ShieldCheck className="w-3.5 h-3.5 text-emerald-400" />
                  )}
                </div>
                <div className="mt-2 text-lg font-semibold font-mono text-sam-text-primary">
                  {safetyState.toUpperCase() === "EMERGENCY_STOP_LATCHED" ? "E-STOP LATCHED" : "NORMAL"}
                </div>
                <div className="mt-1 text-[11px] font-mono text-sam-text-muted">
                  {totalPending} pending request{totalPending !== 1 ? "s" : ""} (resolve in Dock)
                </div>
              </div>
            </div>

            {/* Agent Roles Summary */}
            <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-4">
              <div className="flex items-center justify-between mb-3">
                <h2 className="text-xs font-mono font-semibold uppercase tracking-wider text-sam-text-secondary">
                  Canonical Agent Roles
                </h2>
                <button
                  type="button"
                  onClick={() => setActiveTab("AGENTS")}
                  className="text-[11px] font-mono text-muted-blue-400 hover:underline"
                >
                  Open Agents →
                </button>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                {(agentsData?.system_roles || [
                  { role: "MainAgent", status: "READY", description: "Intent triage" },
                  { role: "PlannerAgent", status: "READY", description: "DAG planning" },
                  { role: "ExecutionAgent", status: "READY", description: "Step execution" },
                  { role: "VerifierAgent", status: "READY", description: "Outcome verification" },
                ]).map((r) => (
                  <div key={r.role} className="bg-graphite-850 border border-graphite-700 rounded p-3">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-mono font-semibold text-sam-text-primary">{r.role}</span>
                      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-graphite-800 text-muted-blue-400 border border-graphite-700">
                        {r.status}
                      </span>
                    </div>
                    <p className="text-[11px] text-sam-text-muted mt-1">{r.description}</p>
                  </div>
                ))}
              </div>
            </div>

            {/* Recent Task Outcomes (read-only list; click opens detail modal w/ artifacts) */}
            <div className="bg-graphite-900 border border-graphite-700 rounded-lg p-4">
              <div className="flex items-center justify-between mb-3">
                <h2 className="text-xs font-mono font-semibold uppercase tracking-wider text-sam-text-secondary">
                  Recent Task Outcomes
                </h2>
                <button
                  type="button"
                  onClick={() => setActiveTab("TASKS")}
                  className="text-[11px] font-mono text-muted-blue-400 hover:underline"
                >
                  Open Tasks →
                </button>
              </div>
              {recentTasks.length === 0 ? (
                <div className="text-xs font-mono text-sam-text-muted py-6 text-center">
                  No recent tasks recorded yet. Submit commands via the SAM Floating Dock.
                </div>
              ) : (
                <div className="divide-y divide-graphite-800">
                  {recentTasks.slice(0, 6).map((t) => {
                    const st = String(t.status || "").toUpperCase();
                    const isOk = st === "COMPLETED";
                    const isFail = st === "FAILED" || st === "CANCELLED";
                    return (
                      <button
                        key={t.task_id}
                        type="button"
                        onClick={() => setSelectedTaskId(t.task_id)}
                        className="w-full py-2.5 flex items-center justify-between gap-3 text-left hover:bg-graphite-850/70 px-2 rounded transition-colors"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          {isOk ? (
                            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
                          ) : isFail ? (
                            <XCircle className="w-3.5 h-3.5 text-rose-400 shrink-0" />
                          ) : (
                            <Clock className="w-3.5 h-3.5 text-amber-400 shrink-0" />
                          )}
                          <span className="text-xs text-sam-text-primary truncate">
                            {t.goal || t.command || t.task_id}
                          </span>
                        </div>
                        <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-graphite-800 border border-graphite-700 text-sam-text-secondary shrink-0">
                          {st}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        )}

        {activeTab === "AGENTS" && <AgentsView />}

        {activeTab === "TASKS" && (
          <TaskList
            onSelectTask={(t) => setSelectedTaskId(t.task_id)}
            refreshTrigger={taskRefreshTrigger}
          />
        )}

        {activeTab === "SYSTEM" && <SystemDiagnostics />}

        {activeTab === "SETTINGS" && <SettingsView />}
      </main>

      {selectedTaskId && (
        <TaskDetailModal
          taskId={selectedTaskId}
          onClose={() => setSelectedTaskId(null)}
          onTaskUpdated={() => setTaskRefreshTrigger((n) => n + 1)}
        />
      )}
    </div>
  );
};

export default App;
