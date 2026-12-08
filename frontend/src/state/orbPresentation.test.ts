import { describe, expect, it } from "vitest";
import { mergeTaskSnapshots, selectOrbPresentation, taskMapping, type OrbApplicationState } from "./orbPresentation";
import type { CanonicalTaskItem, TaskStatus } from "../types/tasks";
const task = (status: TaskStatus, id = "task", version = 1): CanonicalTaskItem => ({
  task_id: id, status, session_id: "session", goal: "PRIVATE USER TEXT", created_at: 1,
  updated_at: version, task_version: version, verification_state: "verified",
});
const state = (tasks: CanonicalTaskItem[] = []): OrbApplicationState => ({ tasks,
  connected: true, synchronized: true, approvalTaskIds: [], listening: false,
  speaking: false, systemState: "IDLE", voiceState: "IDLE" });
describe("authoritative orb selector", () => {
  it.each(Object.entries(taskMapping))("maps %s", (status, expected) => {
    const p = selectOrbPresentation(state([task(status as TaskStatus)]));
    expect([p.animation, p.label, p.agent, p.severity]).toEqual(expected);
    expect(JSON.stringify(p)).not.toContain("PRIVATE USER TEXT");
  });
  it("distinguishes approval, uncertainty and partial completion from idle", () => {
    const approval = selectOrbPresentation({ ...state(), approvalTaskIds: ["a"] });
    expect(approval.approvalRequired).toBe(true);
    expect(approval.severity).toBe("approval");
    expect(selectOrbPresentation(state([task("OUTCOME_UNKNOWN")])).label).toBe("Outcome uncertain");
    expect(selectOrbPresentation(state([task("PARTIALLY_COMPLETED")])).severity).toBe("warning");
  });
  it("never claims success without explicit whole-task verification", () => {
    expect(selectOrbPresentation(state([{ ...task("COMPLETED"), verification_state: "unknown" }])).severity).toBe("warning");
  });
  it("keeps verification distinct from execution", () => {
    expect(selectOrbPresentation(state([task("VERIFYING")])).animation).toBe("solving");
    expect(selectOrbPresentation(state([task("RUNNING")])).animation).toBe("working");
  });
  it("prioritizes attention, foreground, voice, background then idle without mutating tasks", () => {
    const tasks = [task("RUNNING", "foreground"), task("PLANNING", "background")];
    const input = { ...state(tasks), listening: true, foregroundTaskId: "foreground" };
    expect(selectOrbPresentation(input).taskId).toBe("foreground");
    expect(selectOrbPresentation({ ...input, approvalTaskIds: ["background"] }).taskId).toBe("background");
    expect(selectOrbPresentation({ ...input, tasks: [...tasks, task("OUTCOME_UNKNOWN", "uncertain")] }).taskId).toBe("uncertain");
    const voice = selectOrbPresentation({ ...input, foregroundTaskId: undefined });
    expect(voice.animation).toBe("listening");
    expect(voice.background).toHaveLength(2);
    expect(tasks[0].status).toBe("RUNNING");
    expect(selectOrbPresentation(state(tasks)).taskId).toBe("background"); // Stable ID tie-break.
    expect(selectOrbPresentation(state()).label).toBe("Ready");
  });
  it("one completed task cannot hide remaining work", () => {
    expect(selectOrbPresentation(state([task("COMPLETED", "done", 3), task("RUNNING", "busy")])).taskId).toBe("busy");
  });
  it("reconciles mocked reconnect snapshots and ignores older/duplicate events", () => {
    let tasks = mergeTaskSnapshots([], [task("RUNNING")]);
    const reconnect = { type: "INITIAL_STATE", tasks: [task("VERIFYING", "task", 4)] };
    tasks = mergeTaskSnapshots(tasks, reconnect.tasks);
    tasks = mergeTaskSnapshots(tasks, [task("PLANNING", "task", 2), task("RUNNING", "task", 4)]);
    expect(selectOrbPresentation(state(tasks)).label).toBe("Verifying the result");
    expect(selectOrbPresentation({ ...state(tasks), connected: false }).severity).toBe("warning");
  });
  it("safely handles missing and malformed snapshots", () => {
    expect(mergeTaskSnapshots([], [null, {}, { task_id: "x", updated_at: NaN }, { ...task("RUNNING"), task_version: "2" }])).toEqual([]);
    expect(mergeTaskSnapshots([], null)).toEqual([]);
    expect(selectOrbPresentation(state([{ ...task("RUNNING"), status: "NEW_STATE" as TaskStatus }])).label).toBe("Status unavailable");
    expect(selectOrbPresentation({ ...state(), synchronized: false }).label).toBe("Synchronizing task status");
  });
  it("shows only meaningful backend progress", () => {
    expect(selectOrbPresentation(state([task("RUNNING")])).progress).toBeUndefined();
    expect(selectOrbPresentation(state([{ ...task("RUNNING"), step_index: 2, step_count: 4 }])).progress).toEqual({ current: 2, total: 4 });
    expect(selectOrbPresentation(state([{ ...task("RUNNING"), step_index: 5, step_count: 4 }])).progress).toBeUndefined();
  });
  it.each([["searching", "searching"], ["connecting", "connecting"], ["coordinating", "weaving"], ["classifying", "solving"], ["responding", "composing"]])("maps backend activity %s", (phase, animation) => {
    expect(selectOrbPresentation(state([{ ...task("RUNNING"), activity_phase: phase as CanonicalTaskItem["activity_phase"] }])).animation).toBe(animation);
  });
  it("shows plan supersession state cleanly and enforces active_plan_version monotonicity", () => {
    const modTask = { ...task("RUNNING", "t9e", 2), modification_pending: true, active_plan_version: 2 };
    const p = selectOrbPresentation(state([modTask]));
    expect(p.label).toBe("Updating plan");
    expect(p.activity).toBe("Updating execution plan");
    expect(p.animation).toBe("weaving");
    const v2 = { ...task("RUNNING", "t9e", 2), active_plan_version: 2, active_plan_id: "plan_t9e_v2" };
    const staleV1 = { ...task("RUNNING", "t9e", 2), active_plan_version: 1, active_plan_id: "plan_t9e_v1", updated_at: 999 };
    const merged = mergeTaskSnapshots([v2], [staleV1]);
    expect(merged[0].active_plan_version).toBe(2);
    expect(merged[0].active_plan_id).toBe("plan_t9e_v2");
  });

  it("handles reconnect during settlement, clarification, replacement failure, and incremental vs snapshot races", () => {
    // 1. Reconnect during WAITING_FOR_SETTLEMENT keeps "Updating plan" without claiming replacement executes yet
    const settling = {
      ...task("RUNNING", "t_settle", 3),
      modification_pending: true,
      modification_status: "WAITING_FOR_SETTLEMENT",
      active_plan_version: 1,
    };
    const settleOrb = selectOrbPresentation(state([settling]));
    expect(settleOrb.label).toBe("Updating plan");
    expect(settleOrb.animation).toBe("weaving");

    // 2. Reconnect during CLARIFICATION_REQUIRED preserves WAITING_FOR_USER attention state
    const clarifying = {
      ...task("WAITING_FOR_USER", "t_clar", 4),
      active_plan_version: 1,
      modification_status: "CLARIFICATION_REQUIRED",
      modification_pending: false,
    };
    const clarOrb = selectOrbPresentation(state([clarifying]));
    expect(clarOrb.label).toBe("Input required");
    expect(clarOrb.severity).toBe("warning");

    // 3. Replacement failure with prior plan fenced moves cleanly to FAILED / Needs attention
    const failed = { ...task("FAILED", "t_fail", 5), modification_status: "REPLACEMENT_PLANNING_FAILED" };
    expect(selectOrbPresentation(state([failed])).label).toBe("Needs attention");

    // 4. Snapshot racing incremental events ignores equal-task_version stale plan update
    const incV2 = { ...task("RUNNING", "t_race", 5), active_plan_version: 2, updated_at: 100 };
    const snapV1 = { ...task("RUNNING", "t_race", 5), active_plan_version: 1, updated_at: 200 };
    const raced = mergeTaskSnapshots([incV2], [snapV1]);
    expect(raced[0].active_plan_version).toBe(2);
  });

  it("excludes parked historical WAITING_FOR_USER records from active and background orb counts", () => {
    const parked = Array.from({ length: 5 }, (_, i) => ({
      ...task("WAITING_FOR_USER", `old_${i}`, 1),
      is_parked_historical: true,
    }));
    const p = selectOrbPresentation({ ...state(parked), listening: true });
    expect(p.label).toBe("Passive wakeword listening");
    expect(p.background).toHaveLength(0);
  });

  it("renders distinct authoritative voice states without confusing execution_ready or IDLE", () => {
    expect(selectOrbPresentation({ ...state(), micStatus: "PERMISSION_REQUIRED" }).label).toBe("Microphone disabled");
    expect(selectOrbPresentation({ ...state(), listening: true, voiceState: "IDLE" }).label).toBe("Passive wakeword listening");
    expect(selectOrbPresentation({ ...state(), listening: true, voiceState: "ACTIVATING" }).label).toBe("Wakeword detected");
    expect(selectOrbPresentation({ ...state(), listening: true, voiceState: "ACTIVE_LISTENING" }).label).toBe("Active listening");
    expect(selectOrbPresentation({ ...state(), listening: true, voiceState: "ACTIVE_LISTENING", speechDetected: true }).label).toBe("Speech detected");
    expect(selectOrbPresentation({ ...state(), listening: true, voiceState: "TRANSCRIBING" }).label).toBe("Transcribing");
    expect(selectOrbPresentation({ ...state(), listening: true, voiceState: "PROCESSING" }).label).toBe("Understanding your request");
    expect(selectOrbPresentation({ ...state(), listening: true, voiceState: "PROCESSING", modelLoading: true }).label).toBe("Preparing conversational model");
    expect(selectOrbPresentation({ ...state(), listening: true, voiceState: "WAITING_FOR_USER" }).label).toBe("Waiting for follow-up");
    expect(selectOrbPresentation({ ...state(), voiceState: "ERROR", voiceError: "Mic lost" }).label).toBe("Recoverable error");
  });

  it("keeps continuous listening visible after COMPLETED or FAILED commands and system IDLE", () => {
    const completed = { ...task("COMPLETED", "t_done", 2), verification_state: "verified" as const };
    const failed = task("FAILED", "t_err", 3);
    const afterSuccess = selectOrbPresentation({
      ...state([completed]),
      listening: true,
      systemState: "IDLE",
      voiceState: "WAITING_FOR_USER",
    });
    expect(afterSuccess.label).toBe("Waiting for follow-up");
    expect(afterSuccess.activity).toBe("Continuous listening active");

    const afterFailure = selectOrbPresentation({
      ...state([failed]),
      listening: true,
      systemState: "IDLE",
      voiceState: "ACTIVE_LISTENING",
    });
    expect(afterFailure.label).toBe("Active listening");
  });
});
