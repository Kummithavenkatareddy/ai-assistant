import { describe, expect, it } from "vitest";
import {
  applyApprovalResolution,
  markApprovalSubmitted,
  mergePendingApprovalsSnapshot,
} from "./approvalState";
import type { PendingApproval } from "../types/approvals";

function makeApproval(overrides: Partial<PendingApproval> = {}): PendingApproval {
  return {
    approval_id: "appr-1",
    confirmation_id: "conf-1",
    task_id: "task-1:step-1",
    parent_task_id: "task-1",
    step_id: "step-1",
    plan_id: "plan-1",
    plan_version: "1",
    session_id: "sess-1",
    tool_name: "files.delete",
    operation: "delete",
    arguments: { path: "/tmp/a.txt" },
    canonical_resource_id: "/tmp/a.txt",
    human_preview_text: "Delete /tmp/a.txt",
    risk_level: "CONFIRMATION_REQUIRED",
    status: "PENDING",
    created_at_utc: "2026-11-27T00:00:00Z",
    expires_at_utc: "2026-11-27T00:05:00Z",
    ...overrides,
  };
}

describe("approvalState lifecycle reconciliation", () => {
  it("prevents duplicate submission once an approval is SUBMITTED", () => {
    const initial = [makeApproval({ approval_id: "appr-1", status: "PENDING" })];
    const submittedOnce = markApprovalSubmitted(initial, "appr-1", "APPROVED");
    expect(submittedOnce[0].status).toBe("SUBMITTED");
    expect(submittedOnce[0].resolvingDecision).toBe("APPROVED");

    const submittedTwice = markApprovalSubmitted(submittedOnce, "appr-1", "REJECTED");
    expect(submittedTwice[0].status).toBe("SUBMITTED");
    expect(submittedTwice[0].resolvingDecision).toBe("APPROVED");
  });

  it("preserves local SUBMITTED state during concurrent PENDING snapshot refresh", () => {
    const current = [
      makeApproval({ approval_id: "appr-1", status: "SUBMITTED", resolvingDecision: "APPROVED" }),
    ];
    const incoming = [makeApproval({ approval_id: "appr-1", status: "PENDING" })];
    const merged = mergePendingApprovalsSnapshot(current, incoming);
    expect(merged[0].status).toBe("SUBMITTED");
    expect(merged[0].resolvingDecision).toBe("APPROVED");
  });

  it("removes resolved or expired approvals upon authoritative resolution", () => {
    const active = [
      makeApproval({ approval_id: "appr-1", status: "SUBMITTED", resolvingDecision: "APPROVED" }),
      makeApproval({ approval_id: "appr-2", status: "PENDING" }),
    ];
    const afterApprove = applyApprovalResolution(active, "appr-1", "APPROVED");
    expect(afterApprove.map((a) => a.approval_id)).toEqual(["appr-2"]);

    const afterExpire = applyApprovalResolution(afterApprove, "appr-2", "EXPIRED");
    expect(afterExpire).toEqual([]);
  });
});
