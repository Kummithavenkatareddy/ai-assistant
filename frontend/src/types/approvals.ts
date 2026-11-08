export type RiskLevel = "READ_ONLY" | "SAFE_WRITE" | "CONFIRMATION_REQUIRED" | "DANGEROUS";

export interface PendingApproval {
  approval_id: string;
  confirmation_id?: string;
  task_id?: string;
  tool_name: string;
  operation: string;
  arguments: Record<string, any>;
  human_preview_text: string;
  risk_level: RiskLevel;
  status: "PENDING" | "APPROVED" | "REJECTED";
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
  approved_arguments?: Record<string, any>;
}

