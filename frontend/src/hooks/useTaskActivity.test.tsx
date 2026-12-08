import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { useTaskActivity } from "./useTaskActivity";
import { fetchTasks } from "../services/api";
import { webSocketService } from "../services/websocketService";
import type { WebSocketEventMessage } from "../types/events";
vi.mock("../services/api", () => ({ fetchTasks: vi.fn() }));
vi.mock("../services/websocketService", () => ({ webSocketService: { subscribeMessages: vi.fn() } }));
// @ts-ignore React test environment marker
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
it("restores canonical state from mocked WebSocket reconnect and rejects late HTTP snapshots", async () => {
  let receive!: (message: WebSocketEventMessage) => void;
  vi.mocked(webSocketService.subscribeMessages).mockImplementation(cb => { receive = cb; return () => {}; });
  const pending: ((value: any) => void)[] = [];
  vi.mocked(fetchTasks).mockImplementation(() => new Promise(resolve => pending.push(resolve)));
  const container = document.createElement("div");
  const root = createRoot(container);
  function Probe({ connected }: { connected: boolean }) {
    const data = useTaskActivity(connected);
    return <div>{data.synchronized ? data.tasks[0]?.status : "Synchronizing"}</div>;
  }
  const task = (status: string, version: number) => ({ task_id: "t", status, task_version: version, updated_at: version });
  try {
    await act(async () => root.render(<Probe connected />));
    await act(async () => receive({ type: "INITIAL_STATE", tasks: [task("VERIFYING", 4)], timestamp: 4 } as WebSocketEventMessage));
    await act(async () => pending.splice(0).forEach(resolve => resolve({ tasks: [task("RUNNING", 2)] })));
    expect(container.textContent).toBe("VERIFYING");
    await act(async () => root.render(<Probe connected={false} />));
    expect(container.textContent).toBe("Synchronizing");
    await act(async () => root.render(<Probe connected />));
    await act(async () => receive({ type: "INITIAL_STATE", tasks: [task("OUTCOME_UNKNOWN", 5)], timestamp: 5 } as WebSocketEventMessage));
    expect(container.textContent).toBe("OUTCOME_UNKNOWN");
    await act(async () => receive({ type: "CANONICAL_TASK_UPDATED", task_snapshot: task("RUNNING", 3), timestamp: 6 } as WebSocketEventMessage));
    expect(container.textContent).toBe("OUTCOME_UNKNOWN");
    await act(async () => receive({ type: "SYNC_REQUIRED", timestamp: 7 } as WebSocketEventMessage));
    await act(async () => pending.splice(0).forEach(resolve => resolve({ tasks: [task("COMPLETED", 8)] })));
    expect(container.textContent).toBe("COMPLETED");
  } finally { await act(async () => root.unmount()); }
});
