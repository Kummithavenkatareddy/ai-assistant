import React, { useState, useEffect, useCallback } from "react";
import { fetchFilePermissions, FilePermissionsData } from "../../services/api";
import { FolderLock, ShieldCheck, FileText, RefreshCw, AlertTriangle, CheckCircle2, Lock } from "lucide-react";

export const FilesView: React.FC = () => {
  const [data, setData] = useState<FilePermissionsData | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const loadPermissions = useCallback(async () => {
    try {
      const res = await fetchFilePermissions();
      setData(res);
      setError(null);
    } catch (err: any) {
      setError(err?.message || "Failed to load filesystem security telemetry");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadPermissions();
  }, [loadPermissions]);

  return (
    <div className="flex-1 overflow-y-auto p-6 max-w-5xl mx-auto space-y-6 select-none">
      {/* Title & Stats */}
      <div className="flex items-center justify-between border-b border-graphite-700 pb-4">
        <div>
          <h2 className="text-sm font-semibold text-sam-text-primary uppercase tracking-wider font-mono flex items-center gap-2">
            <FolderLock className="w-4 h-4 text-muted-blue-500" />
            Sandbox & Filesystem Permissions
          </h2>
          <p className="text-xs text-sam-text-muted mt-1">
            Enforced at the Python execution boundary. Explicit authorization and cryptographic audit trail.
          </p>
        </div>
        <button
          onClick={() => {
            setLoading(true);
            loadPermissions();
          }}
          className="p-1.5 rounded bg-graphite-850 hover:bg-graphite-800 text-sam-text-secondary hover:text-sam-text-primary border border-graphite-700 transition-colors"
          title="Refresh filesystem permissions"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
        </button>
      </div>

      {error && (
        <div className="p-3 bg-status-error-bg border border-status-error-border text-rose-300 text-xs rounded font-mono flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Security Status Cards */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div className="p-3.5 bg-graphite-900 border border-graphite-700 rounded-lg space-y-1">
          <span className="text-[10px] font-mono text-sam-text-muted uppercase">Root Sandbox</span>
          <div className="flex items-center gap-1.5 text-xs font-mono text-emerald-400 font-bold">
            <ShieldCheck className="w-3.5 h-3.5" />
            PathSanitizer Active
          </div>
          <p className="text-[10px] font-mono text-sam-text-muted truncate mt-1">
            {data?.project_root || "Loading project root..."}
          </p>
        </div>

        <div className="p-3.5 bg-graphite-900 border border-graphite-700 rounded-lg space-y-1">
          <span className="text-[10px] font-mono text-sam-text-muted uppercase">System Shield</span>
          <div className="flex items-center gap-1.5 text-xs font-mono text-emerald-400 font-bold">
            <Lock className="w-3.5 h-3.5" />
            Protected System Paths
          </div>
          <p className="text-[10px] font-mono text-sam-text-muted mt-1">
            System32, Windows, .ssh, .aws protected
          </p>
        </div>

        <div className="p-3.5 bg-graphite-900 border border-graphite-700 rounded-lg space-y-1">
          <span className="text-[10px] font-mono text-sam-text-muted uppercase">Audit Ledger</span>
          <div className="flex items-center gap-1.5 text-xs font-mono text-muted-blue-400 font-bold">
            <CheckCircle2 className="w-3.5 h-3.5" />
            Hash Chained Integrity
          </div>
          <p className="text-[10px] font-mono text-sam-text-muted mt-1">
            Cryptographic SHA-256 state ledger
          </p>
        </div>
      </div>

      {/* Active Granted Scopes */}
      <div className="space-y-3">
        <div className="flex items-center justify-between text-xs font-mono text-sam-text-muted">
          <span>ACTIVE SCOPED PERMISSIONS ({data?.active_grants.length || 0})</span>
          <span>Explicitly authorized paths</span>
        </div>

        {data?.active_grants && data.active_grants.length > 0 ? (
          <div className="bg-graphite-900 border border-graphite-700 rounded-lg divide-y divide-graphite-800">
            {data.active_grants.map((grant, idx) => (
              <div key={idx} className="p-3 flex items-center justify-between gap-3 text-xs font-mono">
                <div className="min-w-0">
                  <span className="text-sam-text-primary block truncate font-medium">
                    {grant.path}
                  </span>
                  <span className="text-[10px] text-sam-text-muted">
                    Session: {grant.session_id} {grant.recursive ? "• Recursive" : ""}
                  </span>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  {grant.scopes.map((s) => (
                    <span
                      key={s}
                      className="px-2 py-0.5 rounded bg-graphite-850 text-muted-blue-400 border border-graphite-700 text-[10px]"
                    >
                      {s}
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="p-5 bg-graphite-900 border border-graphite-700 rounded-lg text-center text-xs font-mono text-sam-text-muted">
            No active scoped grants. External file accesses require trusted user authorization.
          </div>
        )}
      </div>

      {/* Recent Cryptographic Audit Records */}
      <div className="space-y-3">
        <div className="flex items-center justify-between text-xs font-mono text-sam-text-muted">
          <span>RECENT AUDIT LEDGER EVENTS</span>
          <span>Authoritative SQLite Trusted Records</span>
        </div>

        {data?.recent_audit_records && data.recent_audit_records.length > 0 ? (
          <div className="bg-graphite-900 border border-graphite-700 rounded-lg divide-y divide-graphite-800 text-xs font-mono">
            {data.recent_audit_records.map((rec) => (
              <div key={rec.entry_id} className="p-2.5 flex items-center justify-between gap-3">
                <div className="flex items-center gap-2 truncate">
                  <FileText className="w-3.5 h-3.5 text-muted-blue-500 shrink-0" />
                  <span className="text-[11px] text-sam-text-primary truncate">
                    {rec.target_resource}
                  </span>
                </div>
                <div className="flex items-center gap-2 shrink-0 text-[10px]">
                  <span
                    className={`px-1.5 py-0.2 rounded font-bold uppercase ${
                      rec.decision === "APPROVED"
                        ? "bg-status-success-bg text-emerald-300 border border-status-success-border"
                        : "bg-status-error-bg text-rose-300 border border-status-error-border"
                    }`}
                  >
                    {rec.decision}
                  </span>
                  <span className="text-sam-text-muted">
                    {new Date(rec.timestamp * 1000).toLocaleTimeString()}
                  </span>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="p-4 bg-graphite-900 border border-graphite-700 rounded-lg text-center text-xs font-mono text-sam-text-muted">
            No audit records logged yet.
          </div>
        )}
      </div>
    </div>
  );
};

