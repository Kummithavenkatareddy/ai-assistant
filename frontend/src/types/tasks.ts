export type TaskStatus =
  | "CREATED"
  | "QUEUED"
  | "PLANNING"
  | "RUNNING"
  | "WAITING_FOR_USER"
  | "WAITING_FOR_RESOURCE"
  | "PAUSED"
  | "RECOVERING"
  | "VERIFYING"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED"
  | "EXPIRED"
  | "PARTIALLY_COMPLETED"
  | "OUTCOME_UNKNOWN";

export interface CanonicalTaskItem {
  task_version?: number;
  context_version?: number;
  parent_task_id?: string | null;
  correlation_id?: string;
  activity_phase?: "searching" | "connecting" | "coordinating" | "classifying" | "responding" | "verifying" | null;
  activity_summary?: string | null;
  verification_state?: "unknown" | "verifying" | "verified";
  step_index?: number | null;
  step_count?: number | null;
  active_plan_id?: string | null;
  active_plan_version?: number | null;
  modification_pending?: boolean;
  modification_status?: string | null;
  is_parked_historical?: boolean;
  task_id: string;
  session_id: string;
  goal: string;
  status: TaskStatus;
  active_agent?: string;
  active_tool?: string;
  intent?: string;
  command?: string;
  current_step?: string;
  created_at: number;
  updated_at: number;
  completed_at?: number;
  duration_seconds?: number;
}

export interface TaskDetail extends CanonicalTaskItem {
  conversation_id: string;
  intent: string;
  priority: string;
  pending_question?: string;
  waiting_reason?: string;
  execution_owner?: string;
  failure_reason?: string;
  variables: Record<string, any>;
  checkpoints: Array<Record<string, any>>;
  verified_artifacts: Array<Record<string, any>>;
  recovery_state: Record<string, any>;
  active_plan_id?: string | null;
  active_plan_version?: number | null;
  modification_pending?: boolean;
  pending_modification_id?: string | null;
  plan_history?: Array<Record<string, any>>;
  modifications?: Array<Record<string, any>>;
}

export interface TaskEventItem {
  event_id: string | number;
  task_id: string;
  execution_id?: string;
  event_type: string;
  timestamp: number;
  payload: Record<string, any>;
}

// Backwards compatibility alias
export type TaskItem = CanonicalTaskItem;

