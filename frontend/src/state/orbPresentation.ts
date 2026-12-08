import type { OrbState } from "thinking-orbs";
import type { CanonicalTaskItem, TaskStatus } from "../types/tasks";

export type Severity = "neutral" | "active" | "approval" | "warning" | "error" | "success";
export interface OrbPresentation {
  animation: OrbState;
  label: string;
  agent: string;
  activity: string;
  severity: Severity;
  approvalRequired: boolean;
  taskId?: string;
  progress?: { current: number; total: number };
  background: { taskId: string; label: string }[];
}
type Mapping = [OrbState, string, string, Severity];
export const taskMapping: Record<TaskStatus, Mapping> = {
  CREATED: ["breathing", "Request received", "Main Agent", "active"],
  QUEUED: ["breathing", "Task queued", "Orchestrator", "active"],
  PLANNING: ["shaping", "Planning your task", "Planner", "active"],
  RUNNING: ["working", "Executing task", "Executor", "active"],
  WAITING_FOR_USER: ["breathing", "Input required", "Main Agent", "warning"],
  WAITING_FOR_RESOURCE: ["breathing", "Waiting for a resource", "Orchestrator", "warning"],
  PAUSED: ["breathing", "Task paused", "Orchestrator", "neutral"],
  RECOVERING: ["breathing", "Recovering from a failure", "Orchestrator", "error"],
  VERIFYING: ["solving", "Verifying the result", "Verifier", "active"],
  COMPLETED: ["breathing", "Completed and verified", "Verifier", "success"],
  FAILED: ["breathing", "Needs attention", "Orchestrator", "error"],
  CANCELLED: ["breathing", "Task cancelled", "Orchestrator", "neutral"],
  EXPIRED: ["breathing", "Task expired", "Orchestrator", "warning"],
  PARTIALLY_COMPLETED: ["breathing", "Partially completed", "Orchestrator", "warning"],
  OUTCOME_UNKNOWN: ["breathing", "Outcome uncertain", "Verifier", "warning"],
};
const phases: Record<string, Mapping> = {
  verifying: ["solving", "Verifying the result", "Verifier", "active"],
  searching: ["searching", "Searching for information", "Executor", "active"],
  connecting: ["connecting", "Connecting", "Executor", "active"],
  coordinating: ["weaving", "Coordinating task steps", "Orchestrator", "active"],
  classifying: ["solving", "Understanding your request", "Main Agent", "active"],
  responding: ["composing", "Preparing your response", "Main Agent", "active"],
};
const terminal = new Set(["COMPLETED", "FAILED", "CANCELLED", "EXPIRED", "PARTIALLY_COMPLETED"]);
const roles: Record<string, string> = { main: "Main Agent", main_agent: "Main Agent", planner: "Planner", planner_agent: "Planner", executor: "Executor", execution_agent: "Executor", verifier: "Verifier", verifier_agent: "Verifier", orchestrator: "Orchestrator" };
function present(mapping: Mapping): OrbPresentation {
  const [animation, label, agent, severity] = mapping;
  return { animation, label, agent, severity, activity: label, approvalRequired: false, background: [] };
}
function taskPresentation(task: CanonicalTaskItem): OrbPresentation {
  const base = Object.prototype.hasOwnProperty.call(taskMapping, task.status) ? taskMapping[task.status] : undefined;
  if (!base) return present(["breathing", "Status unavailable", "Main Agent", "warning"]);
  if (task.status === "COMPLETED" && task.verification_state !== "verified")
    return { ...present(["breathing", "Completion not verified", "Verifier", "warning"]), taskId: task.task_id };
  const phase = typeof task.activity_phase === "string" && Object.prototype.hasOwnProperty.call(phases, task.activity_phase) ? phases[task.activity_phase] : undefined;
  const result = present(task.status === "RUNNING" && phase || base);
  result.taskId = task.task_id;
  const role = typeof task.active_agent === "string" ? task.active_agent.toLowerCase() : "";
  result.agent = Object.prototype.hasOwnProperty.call(roles, role) ? roles[role] : result.agent;
  // Only a dedicated public summary, never goals, event content or tool output.
  if (task.modification_pending) {
    result.label = "Updating plan";
    result.activity = "Updating execution plan";
    result.animation = "weaving";
  } else if (typeof task.activity_summary === "string") {
    result.activity = task.activity_summary.slice(0, 160);
  }
  if (Number.isInteger(task.step_index) && Number.isInteger(task.step_count) &&
      task.step_index! > 0 && task.step_count! >= task.step_index!)
    result.progress = { current: task.step_index!, total: task.step_count! };
  return result;
}
export interface OrbApplicationState {
  tasks: CanonicalTaskItem[];
  connected: boolean;
  synchronized: boolean;
  approvalTaskIds: (string | undefined)[];
  foregroundTaskId?: string;
  listening: boolean;
  speaking: boolean;
  systemState: string;
  voiceState: string;
  micStatus?: string;
  modelLoading?: boolean;
  speechDetected?: boolean;
  voiceError?: string | null;
  uncertainTranscript?: boolean;
}
export function selectOrbPresentation(state: OrbApplicationState): OrbPresentation {
  const nonParked = state.tasks.filter(t => !t.is_parked_historical);
  const ordered = [...nonParked].sort((a, b) => b.updated_at - a.updated_at || a.task_id.localeCompare(b.task_id));
  const active = ordered.filter(t => !terminal.has(t.status));
  let result: OrbPresentation;
  const activeVoiceProcessing = ["ACTIVATING", "WAKE_CONFIRMED", "ACTIVE_LISTENING", "SPEECH_DETECTED", "TRANSCRIBING", "INPUT_READY", "PROCESSING", "SPEAKING", "WAITING_FOR_USER", "INTERRUPTING", "PREPARING_MODEL"].includes(state.voiceState);
  if (state.approvalTaskIds.length) {
    result = present(["breathing", "Approval required", "Main Agent", "approval"]);
    result.approvalRequired = true;
    result.taskId = state.approvalTaskIds[0];
  } else if (!state.connected || !state.synchronized) {
    result = present(["connecting", state.connected ? "Synchronizing task status" : "Connection lost — status may be stale", "Main Agent", "warning"]);
  } else {
    const attention = active.find(t => ["OUTCOME_UNKNOWN", "WAITING_FOR_USER", "RECOVERING"].includes(t.status));
    const foreground = active.find(t => t.task_id === state.foregroundTaskId);
    if (attention || foreground) result = taskPresentation((attention || foreground)!);
    else if (state.voiceState === "ERROR" || state.micStatus === "ERROR" || Boolean(state.voiceError)) {
      result = present(["breathing", "Recoverable error", "Voice Session", "error"]);
      result.activity = state.voiceError || "Voice input interrupted";
    } else if (state.micStatus === "PERMISSION_REQUIRED" || state.micStatus === "DISABLED") {
      result = present(["breathing", "Microphone disabled", "Voice Session", "warning"]);
      result.activity = "Enable microphone permission for voice interaction";
    } else if (state.speaking || state.voiceState === "SPEAKING") {
      result = present(["composing", "Speaking", "Main Agent", "active"]);
      result.activity = "Playing spoken response";
    } else if ((state.modelLoading && activeVoiceProcessing) || state.voiceState === "PREPARING_MODEL") {
      result = present(["weaving", "Preparing conversational model", "Local Runtime", "active"]);
      result.activity = "Warming conversational runtime";
    } else if (state.voiceState === "TRANSCRIBING" || state.voiceState === "INTERRUPTING") {
      result = present(["searching", "Transcribing", "Speech Engine", "active"]);
      result.activity = "Transcribing your speech";
    } else if (["INPUT_READY", "PROCESSING"].includes(state.voiceState) || ["THINKING", "MAIN_AGENT_CLASSIFICATION_STARTED"].includes(state.systemState)) {
      result = present(phases.classifying);
    } else if (state.voiceState === "ACTIVATING" || state.voiceState === "WAKE_CONFIRMED") {
      result = present(["listening", "Wakeword detected", "Voice Session", "active"]);
      result.activity = "Activating continuous voice";
    } else if (state.voiceState === "SPEECH_DETECTED" || (state.speechDetected && ["ACTIVE_LISTENING", "WAITING_FOR_USER"].includes(state.voiceState))) {
      result = present(["searching", "Speech detected", "Voice Session", "active"]);
      result.activity = "Capturing speech";
    } else if (state.voiceState === "ACTIVE_LISTENING") {
      result = present(["listening", "Active listening", "Voice Session", "active"]);
      result.activity = "Listening for your request";
    } else if (state.voiceState === "WAITING_FOR_USER") {
      result = present(["listening", "Waiting for follow-up", "Voice Session", state.uncertainTranscript ? "warning" : "active"]);
      result.activity = state.uncertainTranscript
        ? "Uncertain speech — please speak again"
        : "Continuous listening active";
    } else if (state.voiceState === "MUTED" || state.micStatus === "MUTED") {
      result = present(["breathing", "Microphone disabled", "Voice Session", "neutral"]);
      result.activity = "Microphone muted";
    } else if (state.listening) {
      result = present(["listening", "Passive wakeword listening", "Voice Session", "neutral"]);
      result.activity = 'Standby — say "Hey SAM"';
    } else if (active.length) result = taskPresentation(active[0]);
    else if (state.systemState === "ERROR") result = present(["breathing", "Needs attention", "Main Agent", "error"]);
    else if (state.systemState === "EXECUTING") result = present(taskMapping.RUNNING);
    else if (state.systemState === "SPEAKING") result = present(phases.responding);
    else if (state.systemState === "WAITING_FOR_CONFIRMATION") {
      result = present(["breathing", "Approval required", "Main Agent", "approval"]);
      result.approvalRequired = true;
    } else if (ordered.length) result = taskPresentation(ordered[0]);
    else result = present(["breathing", "Ready", "Main Agent", "neutral"]);
  }
  result.background = active.filter(t => t.task_id !== result.taskId).map(t => ({ taskId: t.task_id, label: taskPresentation(t).label }));
  return result;
}

// Snapshots carry canonical versions; event arrival order never advances lifecycle.
export function isTaskSnapshot(value: any): value is CanonicalTaskItem {
  return !!value && typeof value.task_id === "string" && typeof value.status === "string" &&
    Number.isFinite(value.updated_at) && Number.isInteger(value.task_version) && value.task_version >= 0 &&
    (value.context_version === undefined || Number.isInteger(value.context_version));
}
export function mergeTaskSnapshots(previous: CanonicalTaskItem[], incoming: unknown): CanonicalTaskItem[] {
  if (!Array.isArray(incoming)) return previous;
  const tasks = new Map(previous.map(t => [t.task_id, t]));
  for (const value of incoming) {
    if (!isTaskSnapshot(value)) continue;
    const old = tasks.get(value.task_id);
    if (old && ((old.task_version || 0) > value.task_version! ||
        ((old.task_version || 0) === value.task_version && (
          (old.active_plan_version || 0) > (value.active_plan_version || 0) ||
          ((old.active_plan_version || 0) === (value.active_plan_version || 0) && (
            (old.context_version || 0) > (value.context_version || 0) ||
            ((old.context_version || 0) === (value.context_version || 0) && old.updated_at >= value.updated_at))))))) continue;
    tasks.set(value.task_id, value);
  }
  return [...tasks.values()];
}
