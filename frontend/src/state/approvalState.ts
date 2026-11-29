import { PendingApproval } from "../types/approvals";

/**
 * Normalize pending approvals from an authoritative snapshot without losing
 * local in-flight SUBMITTED indicators when the item is still PENDING.
 */
export function mergePendingApprovalsSnapshot(
  current: PendingApproval[],
  incoming: PendingApproval[],
): PendingApproval[] {
  const byId = new Map(current.map((item) => [item.approval_id, item]));
  return incoming.map((nextItem) => {
    const existing = byId.get(nextItem.approval_id);
    if (
      existing &&
      existing.status === "SUBMITTED" &&
      nextItem.status === "PENDING"
    ) {
      return {
        ...nextItem,
        status: "SUBMITTED",
        resolvingDecision: existing.resolvingDecision,
      };
    }
    return nextItem;
  });
}

/**
 * Mark a specific approval as SUBMITTED locally when the user clicks Approve or Deny.
 */
export function markApprovalSubmitted(
  approvals: PendingApproval[],
  approvalId: string,
  decision: "APPROVED" | "REJECTED",
): PendingApproval[] {
  return approvals.map((item) =>
    item.approval_id === approvalId && item.status === "PENDING"
      ? { ...item, status: "SUBMITTED", resolvingDecision: decision }
      : item,
  );
}

/**
 * Apply an authoritative APPROVAL_RESOLVED update and expire/remove resolved items safely.
 */
export function applyApprovalResolution(
  approvals: PendingApproval[],
  approvalId: string,
  status: PendingApproval["status"],
): PendingApproval[] {
  return approvals
    .map((item) =>
      item.approval_id === approvalId ? { ...item, status } : item,
    )
    .filter((item) => item.status === "PENDING" || item.status === "SUBMITTED");
}
