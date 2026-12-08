import React, { useState, useEffect, useCallback } from "react";
import { fetchAgents, AgentsPanelState } from "../../services/api";
import { Users, Cpu, AlertCircle, RefreshCw, Layers, ArrowRight } from "lucide-react";

export const AgentsView: React.FC = () => {
  const [data, setData] = useState<AgentsPanelState | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const loadAgents = useCallback(async () => {
    try {
      const res = await fetchAgents();
      setData(res);
      setError(null);
    } catch (err: any) {
      setError(err?.message || "Failed to load authoritative agent telemetry");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAgents();
    const interval = setInterval(loadAgents, 3000);
    return () => clearInterval(interval);
  }, [loadAgents]);

  const getRoleStatusBadge = (status: string) => {
    const s = status.toUpperCase();
    if (s === "ACTIVE" || s === "RUNNING") {
      return (
        <span className="px-2 py-0.5 rounded text-[10px] font-mono font-medium bg-graphite-850 text-muted-blue-400 border border-muted-blue-600/40 flex items-center gap-1">
          <span className="w-1.5 h-1.5 rounded-full bg-muted-blue-400 animate-pulse" />
          ACTIVE
        </span>
      );
    }
    if (s === "WAITING" || s === "BUSY") {
      return (
        <span className="px-2 py-0.5 rounded text-[10px] font-mono font-medium bg-amber-950/40 text-amber-300 border border-amber-800 flex items-center gap-1">
          <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />
          {s}
        </span>
      );
    }
    if (s === "FAILED" || s === "ERROR") {
      return (
        <span className="px-2 py-0.5 rounded text-[10px] font-mono font-medium bg-status-error-bg text-status-error-text border border-status-error-border flex items-center gap-1">
          <AlertCircle className="w-2.5 h-2.5" />
          FAILED
        </span>
      );
    }
    return (
      <span className="px-2 py-0.5 rounded text-[10px] font-mono font-medium bg-graphite-850 text-sam-text-muted border border-graphite-700 flex items-center gap-1">
        <span className="w-1.5 h-1.5 rounded-full bg-sam-text-muted" />
        {s || "IDLE"}
      </span>
    );
  };

  return (
    <div className="flex-1 overflow-y-auto p-6 max-w-5xl mx-auto space-y-6 select-none">
      {/* Title & Stats */}
      <div className="flex items-center justify-between border-b border-graphite-700 pb-4">
        <div>
          <h2 className="text-sm font-semibold text-sam-text-primary uppercase tracking-wider font-mono flex items-center gap-2">
            <Users className="w-4 h-4 text-muted-blue-500" />
            Agent Pool & Orchestration
          </h2>
          <p className="text-xs text-sam-text-muted mt-1">
            Authoritative runtime telemetry for logical system roles and physical worker agents.
          </p>
        </div>
        <button
          onClick={() => {
            setLoading(true);
            loadAgents();
          }}
          className="p-1.5 rounded bg-graphite-850 hover:bg-graphite-800 text-sam-text-secondary hover:text-sam-text-primary border border-graphite-700 transition-colors"
          title="Refresh agent states"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
        </button>
      </div>

      {error && (
        <div className="p-4 bg-status-error-bg border border-status-error-border text-rose-300 text-xs rounded-lg font-mono flex items-center justify-between">
          <div className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
            <span>{error}</span>
          </div>
          <button
            onClick={() => {
              setLoading(true);
              loadAgents();
            }}
            className="px-2.5 py-1 rounded bg-graphite-850 hover:bg-graphite-800 text-sam-text-primary border border-graphite-700 transition-colors"
          >
            Retry Connection
          </button>
        </div>
      )}

      {loading && !data && (
        <div className="p-8 text-center text-xs font-mono text-sam-text-muted space-y-2">
          <RefreshCw className="w-5 h-5 animate-spin mx-auto text-muted-blue-400" />
          <p>Querying authoritative agent orchestration state from backend...</p>
        </div>
      )}

      {data && (
        <>
          {/* Logical Roles Flow */}
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs font-mono text-sam-text-muted">
              <span>LOGICAL ORCHESTRATION ROLES</span>
              <span>{data.system_roles.length} System Roles Configured</span>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
              {data.system_roles.map((r, i) => (
                <div
                  key={r.role}
                  className="p-3.5 bg-graphite-900 border border-graphite-700 rounded-lg flex flex-col justify-between space-y-2.5 relative"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-xs font-bold text-sam-text-primary">
                      {i + 1}. {r.role}
                    </span>
                    {getRoleStatusBadge(r.status)}
                  </div>
                  <p className="text-[11px] text-sam-text-secondary leading-relaxed">
                    {r.description}
                  </p>
                  <div className="text-[10px] font-mono text-sam-text-muted pt-1.5 border-t border-graphite-800 flex items-center gap-1">
                    <Layers className="w-3 h-3 text-muted-blue-500" />
                    <span>Deterministic Flow</span>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Delegation Graph */}
          <div className="p-4 bg-graphite-900 border border-graphite-700 rounded-lg space-y-2">
            <span className="text-[10px] font-mono font-bold uppercase tracking-wider text-sam-text-muted block">
              Authoritative Delegation Pipeline
            </span>
            <div className="flex items-center justify-between flex-wrap gap-2 text-xs font-mono py-2 px-3 bg-graphite-950 rounded border border-graphite-750">
              <span className="text-muted-blue-400 font-semibold">User Request</span>
              <ArrowRight className="w-3.5 h-3.5 text-graphite-600" />
              <span className="text-sam-text-primary">Coordinator</span>
              <ArrowRight className="w-3.5 h-3.5 text-graphite-600" />
              <span className="text-sam-text-primary">Planner (DAG)</span>
              <ArrowRight className="w-3.5 h-3.5 text-graphite-600" />
              <span className="text-sam-text-primary">AgentPool Workers</span>
              <ArrowRight className="w-3.5 h-3.5 text-graphite-600" />
              <span className="text-muted-blue-400 font-semibold">Verifier</span>
            </div>
          </div>

          {/* Actual Worker Pool Telemetry */}
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs font-mono text-sam-text-muted">
              <span>ACTIVE WORKER POOL TELEMETRY</span>
              <span>
                Capacity: {data.actual_agent_pool.filter((w) => w.state === "BUSY" || w.state === "RUNNING").length} /{" "}
                {data.max_active_agents} Concurrent Workers
              </span>
            </div>

            {data.actual_agent_pool.length > 0 ? (
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                {data.actual_agent_pool.map((worker) => {
                  const isBusy = worker.state === "BUSY" || worker.state === "RUNNING";

                  return (
                    <div
                      key={worker.agent_id}
                      className={`p-3.5 bg-graphite-900 border rounded-lg space-y-2.5 transition-colors ${
                        isBusy ? "border-muted-blue-600/60" : "border-graphite-700"
                      }`}
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-mono text-xs font-bold text-sam-text-primary flex items-center gap-1.5">
                          <Cpu className="w-3.5 h-3.5 text-muted-blue-500" />
                          {worker.agent_id}
                        </span>
                        <span
                          className={`px-2 py-0.2 rounded text-[9px] font-mono font-bold uppercase tracking-wider ${
                            isBusy
                              ? "bg-graphite-850 text-muted-blue-400 border border-muted-blue-600"
                              : "bg-graphite-850 text-sam-text-muted border border-graphite-700"
                          }`}
                        >
                          {worker.state}
                        </span>
                      </div>

                      <div className="text-[11px] font-mono space-y-1 text-sam-text-secondary">
                        <div>
                          <span className="text-sam-text-muted">Task ID: </span>
                          {worker.task_id ? (
                            <span className="text-muted-blue-400">{worker.task_id}</span>
                          ) : (
                            <span className="text-sam-text-muted">None (Idle)</span>
                          )}
                        </div>
                        <div>
                          <span className="text-sam-text-muted">Operation: </span>
                          <span>{worker.current_operation || "Standby"}</span>
                        </div>
                        <div>
                          <span className="text-sam-text-muted">Resources: </span>
                          {worker.resources.length > 0 ? (
                            <span className="text-amber-300">{worker.resources.join(", ")}</span>
                          ) : (
                            <span className="text-sam-text-muted">None</span>
                          )}
                        </div>
                      </div>

                      <div className="text-[10px] font-mono text-sam-text-muted pt-2 border-t border-graphite-800 flex items-center justify-between">
                        <span>LLM In-Use: {worker.llm_usage ? "Yes" : "No"}</span>
                        {worker.started_at && (
                          <span>Active: {Math.max(0, Math.round(Date.now() / 1000 - worker.started_at))}s</span>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="p-6 bg-graphite-900 border border-graphite-700 rounded-lg text-center text-xs font-mono text-sam-text-muted">
                No worker agents allocated. Agent pool is standing by.
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
};
