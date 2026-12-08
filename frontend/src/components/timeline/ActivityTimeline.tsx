import React, { useMemo } from "react";
import { UserEventPayload } from "../../types/events";
import {
  CheckCircle2,
  CircleDashed,
  AlertCircle,
  PlayCircle,
  Clock,
  Wrench,
  Layers,
  ShieldAlert,
  FileText,
} from "lucide-react";
import { formatConversationContent } from "../../utils/formatters";

interface ActivityTimelineProps {
  events: UserEventPayload[];
  onSelectTask?: (taskId: string) => void;
}

const TRACKED_EVENT_TYPES = [
  "SUBMITTED",
  "QUEUED",
  "TASK_QUEUED",
  "STARTED",
  "TASK_STARTED",
  "TASK_PROGRESS",
  "PLANNING",
  "PLAN_CREATED",
  "EXECUTING",
  "EXECUTION_STARTED",
  "TOOL_INVOKED",
  "ACTION_IN_PROGRESS",
  "WAITING_APPROVAL",
  "CONFIRMATION_REQUIRED",
  "APPROVAL_RESOLVED",
  "VERIFYING",
  "VERIFICATION_STARTED",
  "VERIFICATION_COMPLETED",
  "TASK_COMPLETED",
  "COMPLETED",
  "TASK_FAILED",
  "FAILED",
  "TASK_CANCELLED",
  "CANCELLED",
  "OUTCOME_UNKNOWN",
  "FILE_OPERATION",
];

export const ActivityTimeline: React.FC<ActivityTimelineProps> = ({ events, onSelectTask }) => {
  // Deduplicate by event_id or signature and sort chronologically
  const taskEvents = useMemo(() => {
    const seen = new Set<string>();
    const filtered: UserEventPayload[] = [];

    for (const ev of events) {
      if (!TRACKED_EVENT_TYPES.includes(ev.type)) continue;

      const key = ev.event_id || `${ev.type}_${ev.task_id || ""}_${ev.timestamp}_${ev.content}`;
      if (!seen.has(key)) {
        seen.add(key);
        filtered.push(ev);
      }
    }

    return filtered.sort((a, b) => a.timestamp - b.timestamp);
  }, [events]);

  return (
    <div className="flex-1 overflow-y-auto p-3.5 space-y-3 bg-graphite-900 border-l border-graphite-700 select-none">
      <div className="flex items-center justify-between pb-2 border-b border-graphite-700">
        <span className="text-[11px] font-semibold text-sam-text-secondary uppercase tracking-wider font-mono">
          Execution Timeline
        </span>
        <span className="text-[10px] font-mono text-sam-text-muted">
          {taskEvents.length} Events
        </span>
      </div>

      {taskEvents.length === 0 ? (
        <div className="h-40 flex flex-col items-center justify-center text-sam-text-muted space-y-1.5 select-none">
          <CircleDashed className="w-6 h-6 text-sam-text-muted animate-spin" />
          <p className="text-xs">Awaiting task events...</p>
        </div>
      ) : (
        <div className="relative border-l border-graphite-750 ml-2.5 space-y-3.5 py-1">
          {taskEvents.map((ev, idx) => {
            const isDone = ev.type === "TASK_COMPLETED" || ev.type === "COMPLETED" || ev.type === "APPROVAL_RESOLVED" || ev.type === "VERIFICATION_COMPLETED";
            const isFail = ev.type === "TASK_FAILED" || ev.type === "FAILED";
            const isCancel = ev.type === "TASK_CANCELLED" || ev.type === "CANCELLED";
            const isConf = ev.type === "CONFIRMATION_REQUIRED" || ev.type === "WAITING_APPROVAL";
            const isTool = ev.type === "TOOL_INVOKED";
            const isPlan = ev.type === "PLANNING" || ev.type === "PLAN_CREATED";
            const isFile = ev.type === "FILE_OPERATION";
            const isVerif = ev.type === "VERIFYING" || ev.type === "VERIFICATION_STARTED";
            const isInProg = ev.type === "ACTION_IN_PROGRESS";
            const isUnknown = ev.type === "OUTCOME_UNKNOWN";
            const isStart = ev.type === "TASK_STARTED" || ev.type === "STARTED" || ev.type === "TASK_QUEUED" || ev.type === "QUEUED" || ev.type === "SUBMITTED" || ev.type === "EXECUTION_STARTED" || ev.type === "EXECUTING";

            const summary = formatConversationContent(ev.content, ev.type);

            return (
              <div key={ev.event_id || idx} className="relative pl-4 group">
                {/* Node icon */}
                <div
                  className={`absolute -left-2 top-0.5 w-4 h-4 rounded-full flex items-center justify-center border ${
                    isDone
                      ? "bg-status-success-bg border-status-success-border text-status-success-text"
                      : isFail
                      ? "bg-status-error-bg border-status-error-border text-status-error-text"
                      : isCancel
                      ? "bg-graphite-850 border-graphite-700 text-sam-text-muted"
                      : isConf
                      ? "bg-status-warning-bg border-status-warning-border text-status-warning-text animate-pulse"
                      : isInProg
                      ? "bg-graphite-850 border-muted-blue-600 text-muted-blue-400"
                      : isUnknown
                      ? "bg-graphite-850 border-amber-600 text-amber-400"
                      : isVerif
                      ? "bg-graphite-850 border-muted-blue-500 text-muted-blue-300"
                      : isTool
                      ? "bg-graphite-850 border-muted-blue-600 text-muted-blue-400"
                      : isPlan
                      ? "bg-graphite-850 border-graphite-600 text-sam-text-secondary"
                      : isFile
                      ? "bg-graphite-850 border-graphite-600 text-muted-blue-400"
                      : isStart
                      ? "bg-graphite-850 border-muted-blue-600 text-muted-blue-400"
                      : "bg-graphite-850 border-graphite-700 text-sam-text-muted"
                  }`}
                >
                  {isDone ? (
                    <CheckCircle2 className="w-2.5 h-2.5" />
                  ) : isFail ? (
                    <AlertCircle className="w-2.5 h-2.5" />
                  ) : isCancel ? (
                    <CircleDashed className="w-2.5 h-2.5 text-sam-text-muted" />
                  ) : isConf ? (
                    <ShieldAlert className="w-2.5 h-2.5" />
                  ) : isInProg ? (
                    <CircleDashed className="w-2.5 h-2.5 animate-spin text-muted-blue-400" />
                  ) : isUnknown ? (
                    <AlertCircle className="w-2.5 h-2.5" />
                  ) : isVerif ? (
                    <CheckCircle2 className="w-2.5 h-2.5" />
                  ) : isTool ? (
                    <Wrench className="w-2.5 h-2.5" />
                  ) : isPlan ? (
                    <Layers className="w-2.5 h-2.5" />
                  ) : isFile ? (
                    <FileText className="w-2.5 h-2.5" />
                  ) : isStart ? (
                    <PlayCircle className="w-2.5 h-2.5" />
                  ) : (
                    <CircleDashed className="w-2.5 h-2.5 animate-spin" />
                  )}
                </div>

                {/* Content */}
                <div className="text-xs">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <span
                      className={`font-mono text-[9px] font-bold uppercase tracking-wider ${
                        isDone
                          ? "text-emerald-400"
                          : isFail
                          ? "text-rose-400"
                          : isConf
                          ? "text-amber-400"
                          : isInProg
                          ? "text-muted-blue-300"
                          : isStart
                          ? "text-muted-blue-400"
                          : "text-sam-text-secondary"
                      }`}
                    >
                      {ev.type.replace("TASK_", "").replace(/_/g, " ")}
                    </span>
                    <span className="text-[9px] font-mono text-sam-text-muted flex items-center gap-1">
                      <Clock className="w-2.5 h-2.5" />
                      {ev.time_str || new Date().toLocaleTimeString()}
                    </span>
                  </div>

                  <p className="text-sam-text-primary mt-0.5 font-mono text-[11px] leading-relaxed break-words">
                    {summary}
                  </p>

                  {/* Component Badges */}
                  <div className="flex items-center gap-1.5 mt-1 flex-wrap text-[9px] font-mono">
                    {ev.task_id && (
                      <button
                        onClick={() => onSelectTask && onSelectTask(ev.task_id!)}
                        className="text-muted-blue-400 hover:text-muted-blue-300 bg-graphite-850 px-1.5 py-0.2 rounded border border-graphite-700 transition-colors"
                      >
                        {ev.task_id.substring(0, 14)}...
                      </button>
                    )}
                    {ev.tool_name && (
                      <span className="text-sam-text-secondary bg-graphite-850 px-1.5 py-0.2 rounded border border-graphite-700">
                        tool: {ev.tool_name}
                      </span>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
