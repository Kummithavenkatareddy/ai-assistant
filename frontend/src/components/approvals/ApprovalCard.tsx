import React, { useState, useEffect } from "react";
import { PendingApproval } from "../../types/approvals";
import { fetchFileDiff, FileDiffResult } from "../../services/api";
import {
  ShieldAlert,
  CheckCircle2,
  XCircle,
  Terminal,
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  FileCode,
  Trash2,
  ArrowRightLeft,
} from "lucide-react";

interface ApprovalCardProps {
  approval: PendingApproval;
  onResolve: (decision: "APPROVED" | "REJECTED", approval: PendingApproval) => void;
  isResolving?: boolean;
}

export const ApprovalCard: React.FC<ApprovalCardProps> = ({
  approval,
  onResolve,
  isResolving,
}) => {
  const [showDetails, setShowDetails] = useState(false);
  const [diffResult, setDiffResult] = useState<FileDiffResult | null>(null);

  const isDangerous = approval.risk_level === "DANGEROUS";
  const isTerminal = approval.tool_name.includes("terminal");
  const isDelete = approval.operation.includes("delete") || approval.tool_name.includes("delete");
  const isMove = approval.operation.includes("move") || approval.tool_name.includes("move");
  const isOverwrite = Boolean(approval.arguments?.overwrite || approval.is_overwrite);
  const isSubmitted = approval.status === "SUBMITTED";
  const isExpired = approval.status === "EXPIRED";
  const isRejected = approval.status === "REJECTED" || approval.status === "REVOKED";
  const isApproved = approval.status === "APPROVED" || approval.status === "CLAIMED" || approval.status === "CONSUMED";
  const buttonsDisabled = Boolean(isResolving || approval.status !== "PENDING");

  // Fetch diff if approval is a file modification
  useEffect(() => {
    const filePath = approval.arguments?.file_path;
    const content = approval.arguments?.content;

    if (filePath && typeof content === "string") {
      fetchFileDiff(filePath, content)
        .then(setDiffResult)
        .catch(() => {});
    }
  }, [approval.arguments]);

  return (
    <div
      className={`rounded-lg border p-3.5 transition-all ${
        isDangerous || isDelete
          ? "border-status-error-border bg-status-error-bg"
          : "border-status-warning-border bg-status-warning-bg"
      }`}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-3 mb-2">
        <div className="flex items-center gap-2">
          <div
            className={`p-1 rounded ${
              isDangerous || isDelete
                ? "bg-rose-950 text-rose-400 border border-rose-900"
                : "bg-amber-950 text-amber-400 border border-amber-900"
            }`}
          >
            {isTerminal ? (
              <Terminal className="w-3.5 h-3.5" />
            ) : isDelete ? (
              <Trash2 className="w-3.5 h-3.5" />
            ) : isMove ? (
              <ArrowRightLeft className="w-3.5 h-3.5" />
            ) : (
              <ShieldAlert className="w-3.5 h-3.5" />
            )}
          </div>

          <div>
            <div className="flex items-center gap-2">
              <span className="font-semibold text-xs text-sam-text-primary">
                Action Approval Required
              </span>
              <span
                className={`text-[9px] font-mono px-1.5 py-0.2 rounded uppercase tracking-wider font-bold border ${
                  isDangerous || isDelete
                    ? "bg-rose-950 text-rose-300 border-rose-800"
                    : "bg-amber-950 text-amber-300 border-amber-800"
                }`}
              >
                {approval.risk_level}
              </span>
            </div>
            <p className="text-[11px] text-sam-text-muted font-mono mt-0.5">
              Tool: <span className="text-sam-text-secondary">{approval.tool_name}</span> | Op:{" "}
              <span className="text-sam-text-secondary">{approval.operation}</span>
            </p>
          </div>
        </div>

        <button
          onClick={() => setShowDetails(!showDetails)}
          className="text-sam-text-muted hover:text-sam-text-primary p-1"
        >
          {showDetails ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
        </button>
      </div>

      {/* Human Preview Text */}
      <div className="bg-graphite-900 rounded p-2.5 text-xs text-sam-text-primary border border-graphite-750 mb-2 font-medium">
        {approval.human_preview_text}
      </div>

      {/* File Deletion Warning Box */}
      {isDelete && (
        <div className="bg-rose-950/40 border border-rose-900/60 rounded p-2 text-xs text-rose-300 mb-2 flex items-center gap-2 font-mono">
          <Trash2 className="w-3.5 h-3.5 text-rose-400 shrink-0" />
          <div>
            <span className="font-semibold">Target: </span>
            <span className="text-sam-text-primary">{approval.arguments?.path || approval.arguments?.file_path}</span>
            <span className="block text-[10px] text-rose-400/80 mt-0.5">
              Recoverable Deletion: Item will be preserved in .sam_trash.
            </span>
          </div>
        </div>
      )}

      {/* File Move Path Box */}
      {isMove && (
        <div className="bg-graphite-850 border border-graphite-700 rounded p-2 text-xs text-muted-blue-300 mb-2 flex items-center gap-2 font-mono">
          <ArrowRightLeft className="w-3.5 h-3.5 text-muted-blue-400 shrink-0" />
          <div className="truncate">
            <span className="text-sam-text-secondary">{approval.arguments?.source_path}</span>
            <span className="text-muted-blue-400 mx-1">→</span>
            <span className="text-sam-text-primary font-semibold">{approval.arguments?.destination_path}</span>
          </div>
        </div>
      )}

      {/* Overwrite Warning Box */}
      {isOverwrite && !isDelete && (
        <div className="bg-amber-950/40 border border-amber-900/60 rounded p-2 text-xs text-amber-300 mb-2 flex items-center gap-2 font-mono">
          <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0" />
          <span>Overwrite active: Destination file will be replaced with automatic backup (.sam_bak_*)</span>
        </div>
      )}

      {/* Unified File Diff Section */}
      {diffResult && diffResult.diff && (
        <div className="mb-2">
          <div className="flex items-center justify-between text-[10px] font-mono text-emerald-400 mb-1">
            <span className="flex items-center gap-1">
              <FileCode className="w-3 h-3" />
              Diff: {diffResult.file_path}
            </span>
            <span className="text-sam-text-muted text-[10px]">
              {diffResult.exists ? "Modified" : "New File"}
            </span>
          </div>
          <pre className="bg-graphite-950 p-2 rounded border border-graphite-700 text-[11px] font-mono overflow-x-auto max-h-40 leading-relaxed whitespace-pre">
            {diffResult.diff.split("\n").map((line, idx) => {
              if (line.startsWith("+") && !line.startsWith("+++")) {
                return (
                  <div key={idx} className="text-emerald-400 bg-emerald-950/30">
                    {line}
                  </div>
                );
              } else if (line.startsWith("-") && !line.startsWith("---")) {
                return (
                  <div key={idx} className="text-rose-400 bg-rose-950/30">
                    {line}
                  </div>
                );
              }
              return (
                <div key={idx} className="text-sam-text-muted">
                  {line}
                </div>
              );
            })}
          </pre>
        </div>
      )}

      {/* Parameter Details Preview */}
      {showDetails && (
        <div className="mb-2">
          <div className="flex items-center justify-between text-[10px] font-mono text-sam-text-muted mb-1">
            <span>Payload Arguments</span>
            <span>ID: {approval.approval_id.slice(0, 12)}...</span>
          </div>
          <pre className="bg-graphite-950 p-2 rounded border border-graphite-700 text-[11px] font-mono text-muted-blue-300 overflow-x-auto max-h-36 leading-relaxed">
            {JSON.stringify(approval.arguments, null, 2)}
          </pre>
        </div>
      )}

      {/* Bound Target Context */}
      {(approval.parent_task_id || approval.step_id || approval.canonical_resource_id) && (
        <div className="mb-2 flex flex-wrap gap-2 text-[10px] font-mono text-sam-text-muted">
          {approval.parent_task_id && (
            <span>Task: {approval.parent_task_id.slice(0, 14)}</span>
          )}
          {approval.step_id && (
            <span>Step: {approval.step_id}</span>
          )}
          {approval.plan_version && (
            <span>Plan v{approval.plan_version}</span>
          )}
          {approval.canonical_resource_id && (
            <span className="truncate max-w-xs">Resource: {approval.canonical_resource_id}</span>
          )}
        </div>
      )}

      {/* Security Notice / Lifecycle Status */}
      <div className="text-[10px] text-sam-text-muted mb-3 flex items-center justify-between gap-2 font-mono">
        <div className="flex items-center gap-1">
          <ShieldAlert className="w-3 h-3 text-sam-text-muted shrink-0" />
          <span>
            {isSubmitted
              ? `Submitting ${approval.resolvingDecision?.toLowerCase() || "decision"}...`
              : isApproved
              ? "Approved — resuming execution."
              : isRejected
              ? approval.reason || `Approval ${approval.status.toLowerCase()}.`
              : isExpired
              ? "Approval expired before resolution."
              : "Bound to step payload and expires automatically if unresolved."}
          </span>
        </div>
        {approval.expires_at_utc && approval.status === "PENDING" && (
          <span className="text-sam-text-muted shrink-0">
            Expires: {new Date(approval.expires_at_utc).toLocaleTimeString()}
          </span>
        )}
      </div>

      {/* Decision Buttons */}
      <div className="flex items-center justify-end gap-2 pt-2 border-t border-graphite-700">
        <button
          onClick={() => onResolve("REJECTED", approval)}
          disabled={buttonsDisabled}
          className="px-3 py-1 rounded text-xs font-mono font-medium text-sam-text-secondary bg-graphite-850 hover:bg-graphite-800 hover:text-white border border-graphite-700 transition-colors flex items-center gap-1.5 disabled:opacity-50"
        >
          <XCircle className="w-3 h-3 text-rose-400" />
          <span>{isSubmitted && approval.resolvingDecision === "REJECTED" ? "Denying..." : "Deny & Abort"}</span>
        </button>

        <button
          onClick={() => onResolve("APPROVED", approval)}
          disabled={buttonsDisabled}
          className={`px-3 py-1 rounded text-xs font-mono font-medium text-white transition-colors flex items-center gap-1.5 disabled:opacity-50 ${
            isDangerous || isDelete
              ? "bg-rose-700 hover:bg-rose-600"
              : "bg-emerald-700 hover:bg-emerald-600"
          }`}
        >
          <CheckCircle2 className="w-3 h-3" />
          <span>{isSubmitted && approval.resolvingDecision === "APPROVED" ? "Authorizing..." : "Authorize & Proceed"}</span>
        </button>
      </div>
    </div>
  );
};
