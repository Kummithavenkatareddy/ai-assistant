export type RiskLevel = "READ_ONLY" | "SAFE_WRITE" | "CONFIRMATION_REQUIRED" | "DANGEROUS";

export type ApprovalStatus =
  | "PENDING"
  | "SUBMITTED"
  | "APPROVED"
  | "REJECTED"
  | "REVOKED"
  | "EXPIRED"
  | "CLAIMED"
  | "CONSUMED"
  | "FAILED_EXECUTION";

export interface PendingApproval {
  approval_id: string;
  confirmation_id?: string;
  task_id?: string;
  parent_task_id?: string | null;
  step_id?: string | null;
  plan_id?: string | null;
  plan_version?: string | null;
  session_id?: string | null;
  tool_name: string;
  operation: string;
  arguments: Record<string, any>;
  canonical_resource_id?: string | null;
  canonical_arg_digest?: string | null;
  human_preview_text: string;
  risk_level: RiskLevel;
  status: ApprovalStatus;
  reason?: string | null;
  resolvingDecision?: "APPROVED" | "REJECTED";
  created_at_utc: string;
  expires_at_utc?: string;
  diff_summary?: string;
  is_overwrite?: boolean;
}

export interface ApprovalResolutionPayload {
  approval_id?: string;
  confirmation_id?: string;
  decision: "APPROVED" | "REJECTED";
  user_id: string;
  session_id?: string | null;
  parent_task_id?: string | null;
  plan_id?: string | null;
  plan_version?: string | null;
  approved_arguments?: Record<string, any>;
}

