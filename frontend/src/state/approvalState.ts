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

/**
 * Evict stale approval cards when a parent task's plan is superseded or approvals
 * are durably revoked (Phase 9E/9F plan-version consistency).
 */
export function reconcileApprovalsOnSupersession(
  approvals: PendingApproval[],
  event: {
    revokedApprovalIds?: string[];
    supersededPlanId?: string | null;
    parentTaskId?: string | null;
    activePlanVersion?: number | null;
  },
): PendingApproval[] {
  const revokedSet = new Set(event.revokedApprovalIds || []);
  const supersededPlanId = event.supersededPlanId || null;
  const parentTaskId = event.parentTaskId || null;
  const activePlanVersion =
    typeof event.activePlanVersion === "number" && Number.isFinite(event.activePlanVersion)
      ? event.activePlanVersion
      : null;

  return approvals.filter((item) => {
    if (revokedSet.has(item.approval_id)) return false;
    if (supersededPlanId && item.plan_id === supersededPlanId) return false;
    if (parentTaskId && activePlanVersion !== null && item.parent_task_id === parentTaskId) {
      const itemVer = item.plan_version !== undefined && item.plan_version !== null
        ? Number(item.plan_version)
        : NaN;
      if (Number.isFinite(itemVer) && itemVer < activePlanVersion) {
        return false;
      }
    }
    return true;
  });
}
