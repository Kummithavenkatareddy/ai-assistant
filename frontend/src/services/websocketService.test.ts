import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { webSocketService } from "./websocketService";

class MockWebSocket {
  static OPEN = 1;
  static instances: MockWebSocket[] = [];
  readyState = MockWebSocket.OPEN;
  onopen: ((ev?: any) => void) | null = null;
  onmessage: ((ev: { data: any }) => void) | null = null;
  onclose: ((ev?: any) => void) | null = null;
  onerror: ((ev?: any) => void) | null = null;
  sent: string[] = [];

  constructor(public url: string) {
    MockWebSocket.instances.push(this);
  }

  send(payload: string) {
    this.sent.push(payload);
  }

  close() {
    this.readyState = 3;
    this.onclose?.();
  }
}

describe("webSocketService listener and reconnect discipline", () => {
  beforeEach(() => {
    MockWebSocket.instances = [];
    (globalThis as any).WebSocket = MockWebSocket as any;
    webSocketService.disconnect();
  });

  afterEach(() => {
    webSocketService.disconnect();
    vi.restoreAllMocks();
  });

  it("delivers each message once per active subscription and cleans up duplicate unsubscribes", () => {
    const received: string[] = [];
    const listener = (msg: any) => received.push(msg.type);

    const unsub1 = webSocketService.subscribeMessages(listener);
    const unsub2 = webSocketService.subscribeMessages(listener);

    webSocketService.setUrl("ws://127.0.0.1:8765/ws");
    webSocketService.connect();
    const ws = MockWebSocket.instances[0];
    ws.onopen?.();
    ws.onmessage?.({ data: JSON.stringify({ type: "SYNC_REQUIRED", timestamp: 1 }) });

    // Distinct Set semantics prevent duplicate invocation of identical listener reference
    expect(received).toEqual(["SYNC_REQUIRED"]);
    unsub1();
    unsub2();

    ws.onmessage?.({ data: JSON.stringify({ type: "INITIAL_STATE", timestamp: 2 }) });
    expect(received).toEqual(["SYNC_REQUIRED"]);
  });

  it("reports offline status on disconnect and rejects sends when disconnected", () => {
    const statuses: string[] = [];
    const unsub = webSocketService.subscribeStatus((s) => statuses.push(s));

    webSocketService.setUrl("ws://127.0.0.1:8765/ws");
    webSocketService.connect();
    const ws = MockWebSocket.instances[0];
    ws.onopen?.();
    expect(statuses).toContain("CONNECTED");

    webSocketService.disconnect();
    expect(statuses[statuses.length - 1]).toBe("DISCONNECTED");
    expect(webSocketService.sendMessage({ type: "PING" })).toBe(false);
    unsub();
  });

  it("survives malformed JSON frames without breaking healthy subscribers", () => {
    const received: string[] = [];
    const unsub = webSocketService.subscribeMessages((msg) => received.push(msg.type));

    webSocketService.setUrl("ws://127.0.0.1:8765/ws");
    webSocketService.connect();
    const ws = MockWebSocket.instances[0];
    ws.onopen?.();

    expect(() => ws.onmessage?.({ data: "{bad-json" })).not.toThrow();
    ws.onmessage?.({ data: JSON.stringify({ type: "TASK_PROGRESS", timestamp: 3 }) });
    expect(received).toEqual(["TASK_PROGRESS"]);
    unsub();
  });
});
