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
});
