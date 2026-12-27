import React from "react";
import { ConnectionStatus, SystemState } from "../../types/events";
import { ShieldAlert, ShieldCheck, RotateCcw, Wifi, WifiOff } from "lucide-react";

interface HeaderProps {
  status: ConnectionStatus;
  systemState: SystemState;
  activeTab: string;
  setActiveTab: (tab: string) => void;
  pendingApprovalsCount: number;
  safetyState?: string;
  onEmergencyStop?: () => void;
  onSafetyReset?: () => void;
}

export const Header: React.FC<HeaderProps> = ({
  status,
  systemState,
  activeTab,
  setActiveTab,
  pendingApprovalsCount,
  safetyState = "normal",
  onEmergencyStop,
  onSafetyReset,
}) => {
  const tabs = ["OVERVIEW", "AGENTS", "TASKS", "SYSTEM", "SETTINGS"];

  const getStateBadge = (state: SystemState) => {
    switch (state) {
      case "LISTENING":
        return {
          label: "LISTENING",
          cls: "bg-graphite-850 text-muted-blue-400 border-muted-blue-600/40",
          dot: "bg-muted-blue-400 animate-pulse",
        };
      case "THINKING":
        return {
          label: "THINKING",
          cls: "bg-graphite-850 text-muted-blue-400 border-muted-blue-500/40",
          dot: "bg-muted-blue-500 animate-pulse",
        };
      case "SPEAKING":
        return {
          label: "SPEAKING",
          cls: "bg-graphite-850 text-muted-blue-400 border-muted-blue-600/40",
          dot: "bg-muted-blue-400",
        };
      case "EXECUTING":
        return {
          label: "EXECUTING",
          cls: "bg-graphite-850 text-muted-blue-400 border-muted-blue-600/40",
          dot: "bg-muted-blue-500",
        };
      case "WAITING_FOR_CONFIRMATION":
        return {
          label: "APPROVAL REQUIRED",
          cls: "bg-status-warning-bg text-status-warning-text border-status-warning-border",
          dot: "bg-status-warning-text animate-pulse",
        };
      case "ERROR":
        return {
          label: "ERROR",
          cls: "bg-status-error-bg text-status-error-text border-status-error-border",
          dot: "bg-status-error-text",
        };
      case "IDLE":
      default:
        return {
          label: "IDLE",
          cls: "bg-graphite-850 text-sam-text-muted border-graphite-700",
          dot: "bg-sam-text-muted",
        };
    }
  };

  const getStatusBadge = (st: ConnectionStatus) => {
    switch (st) {
      case "CONNECTED":
        return {
          icon: <Wifi className="w-3.5 h-3.5 text-muted-blue-400" />,
          label: "Connected",
          textCls: "text-muted-blue-400",
        };
      case "STARTING":
        return {
          icon: <Wifi className="w-3.5 h-3.5 text-amber-400 animate-pulse" />,
          label: "Starting Backend...",
          textCls: "text-amber-400",
        };
      case "CONNECTING":
        return {
          icon: <Wifi className="w-3.5 h-3.5 text-muted-blue-300 animate-pulse" />,
          label: "Connecting...",
          textCls: "text-muted-blue-300",
        };
      case "RECONNECTING":
        return {
          icon: <Wifi className="w-3.5 h-3.5 text-amber-300 animate-pulse" />,
          label: "Reconnecting...",
          textCls: "text-amber-300",
        };
      case "AUTH_FAILED":
        return {
          icon: <WifiOff className="w-3.5 h-3.5 text-rose-400" />,
          label: "Auth Failed",
          textCls: "text-rose-400",
        };
      case "OFFLINE":
      case "DISCONNECTED":
      case "ERROR":
      default:
        return {
          icon: <WifiOff className="w-3.5 h-3.5 text-sam-text-muted" />,
          label: "Offline",
          textCls: "text-sam-text-muted",
        };
    }
  };

  const badge = getStateBadge(systemState);
  const connBadge = getStatusBadge(status);

  return (
    <header className="h-12 border-b border-graphite-700 bg-graphite-900 px-4 flex items-center justify-between select-none shrink-0">
      {/* Brand & System Status */}
      <div className="flex items-center gap-3">
        <div className="flex items-center gap-2">
          <div className="w-6 h-6 rounded bg-graphite-800 border border-graphite-600 flex items-center justify-center font-bold text-xs text-muted-blue-400 font-mono">
            S
          </div>
          <div className="flex items-center gap-2">
            <span className="font-semibold text-xs tracking-wider text-sam-text-primary uppercase font-mono">
              SAM
            </span>
            <span className="text-[10px] px-1.5 py-0.5 rounded bg-graphite-800 text-sam-text-muted font-mono border border-graphite-700">
              Dashboard
            </span>
          </div>
        </div>

        {/* State Pill */}
        <div
          className={`px-2 py-0.5 rounded text-[10px] font-mono font-medium border flex items-center gap-1.5 ${badge.cls}`}
        >
          <span className={`w-1.5 h-1.5 rounded-full ${badge.dot}`} />
          <span>{badge.label}</span>
        </div>
      </div>

      {/* Primary Navigation Tabs */}
      <nav className="flex items-center gap-1">
        {tabs.map((tab) => {
          const isActive = activeTab === tab;
          const isPending = (tab === "TASKS" || tab === "OVERVIEW") && pendingApprovalsCount > 0;

          return (
            <button
              key={tab}
              onClick={() => setActiveTab(tab)}
              className={`px-3 py-1 rounded text-xs font-medium transition-colors relative font-mono ${
                isActive
                  ? "bg-graphite-800 text-muted-blue-400 border border-graphite-700 shadow-sm"
                  : "text-sam-text-secondary hover:text-sam-text-primary hover:bg-graphite-850 border border-transparent"
              }`}
            >
              {tab}
              {isPending && tab === "TASKS" && (
                <span className="ml-1.5 px-1 py-0.2 rounded bg-amber-950 text-amber-300 border border-amber-800 text-[9px] font-bold">
                  {pendingApprovalsCount}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      {/* Trust, Safety Controls & Connection Status */}
      <div className="flex items-center gap-3">
        {safetyState.toUpperCase() === "EMERGENCY_STOP_LATCHED" ? (
          onSafetyReset && (
            <button
              type="button"
              onClick={onSafetyReset}
              title="Emergency Stop latched — click to reset safety latch (does not resume cancelled tasks)"
              className="px-2 py-0.5 rounded text-[10px] font-mono font-bold border border-rose-500/60 bg-rose-950/80 text-rose-200 hover:bg-rose-900 flex items-center gap-1 transition-colors"
            >
              <RotateCcw className="w-3 h-3" />
              <span>E-STOP LATCHED · RESET</span>
            </button>
          )
        ) : (
          onEmergencyStop && (
            <button
              type="button"
              onClick={onEmergencyStop}
              title="Emergency Stop — halt autonomous execution immediately"
              className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold border border-rose-700/60 bg-rose-950/40 text-rose-300 hover:bg-rose-900/70 flex items-center gap-1 transition-colors"
            >
              <ShieldAlert className="w-3 h-3" />
              <span>{safetyState.toUpperCase() === "TAKEOVER_PAUSED" ? "TAKEOVER · E-STOP" : "E-STOP"}</span>
            </button>
          )
        )}

        <div className="flex items-center gap-1.5 text-xs font-mono text-sam-text-muted">
          <ShieldCheck className="w-3.5 h-3.5 text-muted-blue-500" />
          <span className="hidden sm:inline text-[11px] text-sam-text-secondary">
            Trusted Approvals
          </span>
        </div>

        <div className="h-3 w-px bg-graphite-700" />

        <div className="flex items-center gap-1.5 text-xs font-mono">
          {connBadge.icon}
          <span className={`text-[11px] hidden sm:inline ${connBadge.textCls}`}>
            {connBadge.label}
          </span>
        </div>
      </div>
    </header>
  );
};
