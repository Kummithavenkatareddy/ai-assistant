import React, { useState, useEffect, useCallback, useRef } from "react";
import { CanonicalTaskItem, TaskStatus } from "../../types/tasks";
import { fetchTasks, cancelTask } from "../../services/api";
import {
  ListFilter,
  RefreshCw,
  Clock,
  XCircle,
  CheckCircle2,
  AlertCircle,
  PlayCircle,
  Layers,
  ShieldAlert,
} from "lucide-react";
import { formatConversationContent, formatDuration } from "../../utils/formatters";

interface TaskListProps {
  onSelectTask: (task: CanonicalTaskItem) => void;
  activeSessionId?: string;
  refreshTrigger?: number;
}

const CANCELLABLE_STATUSES: TaskStatus[] = [
  "CREATED",
  "QUEUED",
  "PLANNING",
  "RUNNING",
  "WAITING_FOR_USER",
  "WAITING_FOR_RESOURCE",
  "PAUSED",
];

export const TaskList: React.FC<TaskListProps> = ({
  onSelectTask,
  activeSessionId,
  refreshTrigger,
}) => {
  const [filter, setFilter] = useState<string>("ALL");
  const [tasks, setTasks] = useState<CanonicalTaskItem[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const requestVersion = useRef(0);

  const loadTasks = useCallback(async () => {
    const version = ++requestVersion.current;
    setLoading(true);
    try {
      const statusParam = filter === "ALL" ? undefined : filter;
      const res = await fetchTasks(statusParam, activeSessionId, 50);
      if (version === requestVersion.current) setTasks(res.tasks);
    } catch (err) {
      console.warn("Failed to load tasks:", err);
    } finally {
      if (version === requestVersion.current) setLoading(false);
    }
  }, [filter, activeSessionId]);

  useEffect(() => {
    loadTasks();
    return () => { requestVersion.current += 1; };
  }, [loadTasks, refreshTrigger]);

  const handleCancel = async (e: React.MouseEvent, taskId: string) => {
    e.stopPropagation();
    if (!window.confirm(`Cancel task ${taskId.slice(0, 16)}?`)) {
      return;
    }

    setCancellingId(taskId);
    try {
      await cancelTask(taskId, "Cancelled by user via Task List");
      await loadTasks();
    } catch (err) {
      console.error("Failed to cancel task:", err);
    } finally {
      setCancellingId(null);
    }
  };

  const getStatusBadge = (status: TaskStatus) => {
    switch (status) {
      case "COMPLETED":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-status-success-bg text-status-success-text border border-status-success-border">
            <CheckCircle2 className="w-2.5 h-2.5" />
            COMPLETED
          </span>
        );
      case "FAILED":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-status-error-bg text-status-error-text border border-status-error-border">
            <AlertCircle className="w-2.5 h-2.5" />
            FAILED
          </span>
        );
      case "CANCELLED":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-graphite-850 text-sam-text-muted border border-graphite-700">
            <XCircle className="w-2.5 h-2.5" />
            CANCELLED
          </span>
        );
      case "RUNNING":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-graphite-850 text-muted-blue-400 border border-muted-blue-600 animate-pulse">
            <PlayCircle className="w-2.5 h-2.5" />
            RUNNING
          </span>
        );
      case "PLANNING":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-graphite-850 text-sam-text-secondary border border-graphite-600 animate-pulse">
            <Layers className="w-2.5 h-2.5" />
            PLANNING
          </span>
        );
      case "WAITING_FOR_USER":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-status-warning-bg text-status-warning-text border border-status-warning-border">
            <ShieldAlert className="w-2.5 h-2.5" />
            APPROVAL NEEDED
          </span>
        );
      case "OUTCOME_UNKNOWN":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-amber-950/60 text-amber-300 border border-amber-700">
            <AlertCircle className="w-2.5 h-2.5" />
            OUTCOME UNKNOWN
          </span>
        );
      case "PARTIALLY_COMPLETED":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-amber-950/50 text-amber-300 border border-amber-800">
            PARTIAL
          </span>
        );
      case "EXPIRED":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-graphite-850 text-amber-400 border border-amber-900">
            EXPIRED
          </span>
        );
      case "PAUSED":
      case "WAITING_FOR_RESOURCE":
      case "RECOVERING":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-graphite-850 text-sam-text-secondary border border-graphite-600">
            {status}
          </span>
        );
      case "VERIFYING":
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-graphite-850 text-muted-blue-300 border border-muted-blue-600">
            VERIFYING
          </span>
        );
      case "QUEUED":
      default:
        return (
          <span className="flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded uppercase tracking-wider font-bold bg-graphite-850 text-sam-text-secondary border border-graphite-700">
            QUEUED
          </span>
        );
    }
  };

  return (
    <div className="space-y-4 select-none">
      {/* Filters and Controls */}
      <div className="flex items-center justify-between gap-3 pb-3 border-b border-graphite-700">
        <div className="flex items-center gap-1 bg-graphite-900 p-1 rounded border border-graphite-700 text-xs font-mono">
          <ListFilter className="w-3.5 h-3.5 text-sam-text-muted ml-1 mr-0.5" />
          {["ALL", "ACTIVE", "COMPLETED", "FAILED", "CANCELLED"].map((cat) => (
            <button
              key={cat}
              onClick={() => setFilter(cat)}
              className={`px-2 py-0.5 rounded transition-colors ${
                filter === cat
                  ? "bg-graphite-800 text-muted-blue-400 font-bold border border-graphite-700"
                  : "text-sam-text-muted hover:text-sam-text-primary"
              }`}
            >
              {cat}
            </button>
          ))}
        </div>

        <button
          onClick={loadTasks}
          disabled={loading}
          className="p-1.5 rounded bg-graphite-850 text-sam-text-secondary hover:text-white hover:bg-graphite-800 border border-graphite-700 transition-colors flex items-center gap-1 text-xs disabled:opacity-50"
          title="Refresh task list"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin text-muted-blue-400" : ""}`} />
          <span className="font-mono text-[11px] hidden sm:inline">Refresh</span>
        </button>
      </div>

      {/* Task List Items */}
      {tasks.length === 0 ? (
        <div className="p-8 text-center bg-graphite-900 rounded-lg border border-graphite-700 text-sam-text-muted space-y-1">
          <p className="text-xs font-medium text-sam-text-secondary">No tasks found</p>
          <p className="text-[11px]">
            {filter === "ALL"
              ? "Submit an instruction in the SAM prompt input to create a task."
              : `No tasks matching filter '${filter}'.`}
          </p>
        </div>
      ) : (
        <div className="space-y-2">
          {tasks.map((task) => {
            const isCancellable = CANCELLABLE_STATUSES.includes(task.status);
            const isCancelling = cancellingId === task.task_id;
            const formattedTime = new Date(task.created_at * 1000).toLocaleTimeString([], {
              hour: "2-digit",
              minute: "2-digit",
              second: "2-digit",
            });
            const taskDuration = task.updated_at && task.created_at ? Math.max(0, task.updated_at - task.created_at) : 0;
            const readableGoal = formatConversationContent(task.goal || task.command || "Executing task");

            return (
              <div
                key={task.task_id}
                onClick={() => onSelectTask(task)}
                className="group p-3 bg-graphite-900 hover:bg-graphite-850 border border-graphite-700 hover:border-graphite-600 rounded-lg transition-colors cursor-pointer"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="space-y-1 min-w-0 flex-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-mono text-[11px] text-muted-blue-400 font-semibold">
                        {task.task_id.slice(0, 18)}...
                      </span>
                      {getStatusBadge(task.status)}
                      <span className="text-[10px] font-mono text-sam-text-muted flex items-center gap-1">
                        <Clock className="w-2.5 h-2.5" />
                        {formattedTime} ({formatDuration(taskDuration)})
                      </span>
                    </div>

                    <p className="text-xs font-medium text-sam-text-primary truncate">
                      {readableGoal}
                    </p>

                    <div className="flex items-center gap-3 text-[10px] font-mono text-sam-text-muted pt-0.5 flex-wrap">
                      <span>Intent: {task.intent || "generic"}</span>
                      {task.active_plan_version && (
                        <span>Plan v{task.active_plan_version}</span>
                      )}
                      {task.modification_pending && (
                        <span className="text-amber-300">Updating plan…</span>
                      )}
                      {task.current_step && (
                        <span>Step: {formatConversationContent(task.current_step)}</span>
                      )}
                      {task.browser_progress?.current_milestone && (
                        <span className="px-1.5 py-0.5 rounded bg-muted-blue-500/10 border border-muted-blue-500/20 text-muted-blue-300">
                          Milestone: {task.browser_progress.current_milestone}
                        </span>
                      )}
                      {task.browser_progress?.paused_reason && (
                        <span className="px-1.5 py-0.5 rounded bg-amber-950/60 border border-amber-700/60 text-amber-300">
                          Paused: {task.browser_progress.paused_reason}
                        </span>
                      )}
                    </div>
                    {task.browser_progress?.verified_summary && (
                      <p className="text-[11px] font-mono text-emerald-300/90 truncate pt-0.5">
                        {task.browser_progress.verified_summary}
                      </p>
                    )}
                  </div>

                  {isCancellable && (
                    <button
                      onClick={(e) => handleCancel(e, task.task_id)}
                      disabled={isCancelling}
                      className="px-2 py-1 rounded bg-graphite-850 hover:bg-status-error-bg text-sam-text-muted hover:text-rose-400 border border-graphite-700 hover:border-status-error-border text-[10px] font-mono transition-colors shrink-0 disabled:opacity-50"
                      title="Cancel running task"
                    >
                      {isCancelling ? "Cancelling..." : "Cancel"}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
