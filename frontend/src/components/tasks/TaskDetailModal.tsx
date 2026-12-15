import React, { useState, useEffect } from "react";
import { TaskDetail, TaskEventItem } from "../../types/tasks";
import { fetchTaskDetail, fetchTaskEvents, cancelTask } from "../../services/api";
import {
  X,
  AlertTriangle,
  Terminal,
} from "lucide-react";
import { formatConversationContent, formatDuration } from "../../utils/formatters";

interface TaskDetailModalProps {
  taskId: string;
  onClose: () => void;
  onTaskUpdated?: () => void;
}

export const TaskDetailModal: React.FC<TaskDetailModalProps> = ({
  taskId,
  onClose,
  onTaskUpdated,
}) => {
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [events, setEvents] = useState<TaskEventItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [cancelling, setCancelling] = useState<boolean>(false);

  useEffect(() => {
    let mounted = true;
    async function loadData() {
      setLoading(true);
      try {
        const [det, ev] = await Promise.all([
          fetchTaskDetail(taskId),
          fetchTaskEvents(taskId),
        ]);
        if (mounted) {
          setDetail(det);
          setEvents(ev.events);
        }
      } catch (err) {
        console.warn("Failed loading task detail:", err);
      } finally {
        if (mounted) setLoading(false);
      }
    }
    loadData();
    return () => {
      mounted = false;
    };
  }, [taskId]);

  const handleCancel = async () => {
    if (!window.confirm("Cancel this running task?")) return;
    setCancelling(true);
    try {
      await cancelTask(taskId, "Cancelled by user via Task Detail modal");
      const det = await fetchTaskDetail(taskId);
      setDetail(det);
      if (onTaskUpdated) onTaskUpdated();
    } catch (err) {
      console.error("Cancel failed:", err);
    } finally {
      setCancelling(false);
    }
  };

  const isCancellable = detail && ["CREATED", "QUEUED", "PLANNING", "RUNNING", "WAITING_FOR_USER"].includes(detail.status);
  const duration = detail?.created_at && detail?.updated_at ? Math.max(0, detail.updated_at - detail.created_at) : 0;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-graphite-950/80 backdrop-blur-sm select-none">
      <div className="relative w-full max-w-2xl max-h-[85vh] bg-graphite-900 border border-graphite-700 rounded-lg shadow-2xl flex flex-col overflow-hidden text-sam-text-primary">
        {/* Header */}
        <div className="flex items-center justify-between p-3.5 border-b border-graphite-700 bg-graphite-950">
          <div className="flex items-center gap-2 min-w-0">
            <span className="font-mono text-xs font-semibold text-muted-blue-400 truncate">
              {taskId}
            </span>
            {detail && (
              <span className="text-[9px] font-mono px-2 py-0.2 rounded uppercase tracking-wider font-bold bg-graphite-850 text-sam-text-secondary border border-graphite-700">
                {detail.status}
              </span>
            )}
          </div>

          <button
            onClick={onClose}
            className="p-1 text-sam-text-muted hover:text-white rounded hover:bg-graphite-850 transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Content Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {loading ? (
            <div className="h-48 flex items-center justify-center text-xs font-mono text-sam-text-muted">
              Loading task execution details...
            </div>
          ) : (
            <>
              {/* Goal Description */}
              <div className="p-3 bg-graphite-950 rounded border border-graphite-700 space-y-1">
                <span className="text-[10px] font-mono text-sam-text-muted uppercase">Target Goal</span>
                <p className="text-xs font-medium text-sam-text-primary">
                  {formatConversationContent(detail?.goal || detail?.command || "No goal specified")}
                </p>
              </div>

              {/* Metadata Grid */}
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs font-mono">
                <div className="p-2.5 bg-graphite-950 rounded border border-graphite-750">
                  <span className="text-[10px] text-sam-text-muted block">Intent</span>
                  <span className="text-sam-text-primary font-medium">{detail?.intent || "generic"}</span>
                </div>
                <div className="p-2.5 bg-graphite-950 rounded border border-graphite-750">
                  <span className="text-[10px] text-sam-text-muted block">Duration</span>
                  <span className="text-sam-text-primary font-medium">{formatDuration(duration)}</span>
                </div>
                <div className="p-2.5 bg-graphite-950 rounded border border-graphite-750">
                  <span className="text-[10px] text-sam-text-muted block">Created</span>
                  <span className="text-sam-text-primary font-medium">
                    {detail?.created_at ? new Date(detail.created_at * 1000).toLocaleTimeString() : "N/A"}
                  </span>
                </div>
                <div className="p-2.5 bg-graphite-950 rounded border border-graphite-750">
                  <span className="text-[10px] text-sam-text-muted block">Owner / Plan</span>
                  <span className="text-sam-text-primary font-medium">
                    {detail?.execution_owner || "DEFAULT"}
                    {detail?.active_plan_version ? ` · v${detail.active_plan_version}` : ""}
                  </span>
                </div>
              </div>

              {detail?.modification_pending && (
                <div className="p-3 bg-status-warning-bg border border-status-warning-border rounded text-xs font-mono text-amber-300 flex items-start gap-2">
                  <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                  <div>
                    <span className="font-bold">Plan Supersession In Progress: </span>
                    Fencing previous plan and settling any active step before replacement activates.
                  </div>
                </div>
              )}

              {detail?.plan_history && detail.plan_history.length > 0 && (
                <div className="space-y-1.5">
                  <span className="text-[10px] font-mono font-bold uppercase text-sam-text-muted block">
                    Plan Versions ({detail.plan_history.length})
                  </span>
                  <div className="bg-graphite-950 border border-graphite-700 rounded divide-y divide-graphite-800 text-[11px] font-mono">
                    {detail.plan_history.map((p) => (
                      <div key={String(p.plan_id)} className="px-2.5 py-1.5 flex items-center justify-between gap-2">
                        <span className="text-sam-text-primary truncate">
                          v{p.version ?? "?"} ({String(p.plan_id || "")})
                        </span>
                        <span className="text-sam-text-muted uppercase">
                          {p.is_active ? `ACTIVE · ${p.status}` : String(p.status || "")}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {detail?.browser_progress && (
                <div className="p-3 bg-graphite-950 border border-graphite-700 rounded space-y-2 text-xs font-mono">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[10px] font-bold uppercase text-muted-blue-400">
                      Browser Automation Progress
                    </span>
                    {detail.browser_progress.state && (
                      <span className="text-[10px] text-sam-text-muted uppercase">
                        {detail.browser_progress.state}
                      </span>
                    )}
                  </div>
                  {detail.browser_progress.current_milestone && (
                    <div className="text-sam-text-primary">
                      Current Milestone: <span className="text-muted-blue-300">{detail.browser_progress.current_milestone}</span>
                    </div>
                  )}
                  {detail.browser_progress.safe_url && (
                    <div className="text-[11px] text-sam-text-muted truncate">
                      Page: {detail.browser_progress.safe_url}
                    </div>
                  )}
                  {detail.browser_progress.completed_milestones && detail.browser_progress.completed_milestones.length > 0 && (
                    <div className="text-[11px] text-emerald-300">
                      Completed: {detail.browser_progress.completed_milestones.join(" -> ")}
                    </div>
                  )}
                  {detail.browser_progress.pending_milestones && detail.browser_progress.pending_milestones.length > 0 && (
                    <div className="text-[11px] text-sam-text-muted">
                      Remaining: {detail.browser_progress.pending_milestones.join(" -> ")}
                    </div>
                  )}
                  {detail.browser_progress.paused_reason && (
                    <div className="text-[11px] text-amber-300">
                      Paused Reason: {detail.browser_progress.paused_reason}
                    </div>
                  )}
                  {detail.browser_progress.verified_summary && (
                    <div className="text-[11px] text-emerald-200">
                      Verified Summary: {detail.browser_progress.verified_summary}
                    </div>
                  )}
                </div>
              )}

              {/* Status-Specific Attention Banners */}
              {detail?.status === "WAITING_FOR_USER" && (
                <div className="p-3 bg-status-warning-bg border border-status-warning-border rounded text-xs font-mono text-amber-300 flex items-start gap-2">
                  <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                  <div>
                    <span className="font-bold">Awaiting Human Approval: </span>
                    {formatConversationContent(detail?.waiting_reason || detail?.pending_question || "Action paused pending user authorization")}
                  </div>
                </div>
              )}

              {detail?.status === "OUTCOME_UNKNOWN" && (
                <div className="p-3 bg-amber-950/50 border border-amber-700 rounded text-xs font-mono text-amber-200 flex items-start gap-2">
                  <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
                  <div>
                    <span className="font-bold">Outcome Uncertain: </span>
                    Execution outcome could not be confirmed safely; blind retry blocked pending reconciliation.
                  </div>
                </div>
              )}

              {(detail?.status === "FAILED" || detail?.status === "PARTIALLY_COMPLETED" || detail?.status === "EXPIRED") && (
                <div className="p-3 bg-status-error-bg border border-status-error-border rounded text-xs font-mono text-rose-300 flex items-start gap-2">
                  <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                  <div>
                    <span className="font-bold">{detail?.status === "PARTIALLY_COMPLETED" ? "Partial Execution: " : detail?.status === "EXPIRED" ? "Approval Expired: " : "Execution Error: "}</span>
                    {formatConversationContent(detail?.failure_reason || detail?.waiting_reason || "Deterministic task execution stopped")}
                  </div>
                </div>
              )}

              {/* Execution Events Timeline */}
              <div className="space-y-2">
                <span className="text-[10px] font-mono font-bold uppercase text-sam-text-muted block">
                  Authoritative Task Event Log ({events.length})
                </span>

                {events.length > 0 ? (
                  <div className="bg-graphite-950 border border-graphite-700 rounded divide-y divide-graphite-800 text-xs font-mono max-h-48 overflow-y-auto">
                    {events.map((ev, i) => (
                      <div key={ev.event_id || i} className="p-2 flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 truncate">
                          <Terminal className="w-3 h-3 text-muted-blue-400 shrink-0" />
                          <span className="text-sam-text-primary text-[11px] truncate">
                            {ev.event_type}
                          </span>
                        </div>
                        <span className="text-[10px] text-sam-text-muted shrink-0">
                          {new Date(ev.timestamp * 1000).toLocaleTimeString()}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="p-3 bg-graphite-950 border border-graphite-700 rounded text-center text-xs font-mono text-sam-text-muted">
                    No individual tool events recorded for this task.
                  </div>
                )}
              </div>
            </>
          )}
        </div>

        {/* Footer */}
        <div className="p-3 border-t border-graphite-700 bg-graphite-950 flex items-center justify-between">
          <div>
            {isCancellable && (
              <button
                onClick={handleCancel}
                disabled={cancelling}
                className="px-3 py-1 rounded bg-status-error-bg hover:bg-rose-950 text-rose-300 border border-status-error-border text-xs font-mono transition-colors disabled:opacity-50"
              >
                {cancelling ? "Cancelling..." : "Cancel Task"}
              </button>
            )}
          </div>
          <button
            onClick={onClose}
            className="px-3 py-1 rounded bg-graphite-850 hover:bg-graphite-800 text-sam-text-secondary hover:text-white border border-graphite-700 text-xs font-mono transition-colors"
          >
            Close
          </button>
        </div>
      </div>
    </div>
  );
};
