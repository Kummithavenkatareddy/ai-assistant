import { ConnectionStatus, WebSocketEventMessage, SystemState } from "../types/events";
import { getApiSessionToken } from "./api";

let defaultWsUrl = import.meta.env.VITE_WS_URL || "ws://127.0.0.1:8765/ws";

type MessageListener = (msg: WebSocketEventMessage) => void;
type BinaryListener = (buffer: ArrayBuffer) => void;
type StatusListener = (status: ConnectionStatus) => void;
type StateListener = (state: SystemState) => void;

class WebSocketService {
  private static instance: WebSocketService | null = null;

  private ws: WebSocket | null = null;
  private wsUrl: string = defaultWsUrl;
  private sessionToken: string | null = null;
  private status: ConnectionStatus = "CONNECTING";
  private systemState: SystemState = "IDLE";
  private reconnectTimeout: any = null;
  private heartbeatInterval: any = null;
  private backoffDelay: number = 1000;
  private isExplicitDisconnect: boolean = false;
  private connectAttempts: number = 0;

  private messageListeners: Set<MessageListener> = new Set();
  private binaryListeners: Set<BinaryListener> = new Set();
  private statusListeners: Set<StatusListener> = new Set();
  private stateListeners: Set<StateListener> = new Set();

  private constructor() {}

  public static getInstance(): WebSocketService {
    if (!WebSocketService.instance) {
      WebSocketService.instance = new WebSocketService();
    }
    return WebSocketService.instance;
  }

  public setUrl(url: string): void {
    if (this.wsUrl !== url) {
      this.wsUrl = url;
      if (this.status === "CONNECTED" || this.status === "CONNECTING") {
        this.reconnect();
      }
    }
  }

  public setSessionToken(token: string | null): void {
    if (this.sessionToken !== token) {
      this.sessionToken = token;
      // Reconnect if we have a fresh token or if currently in auth failed state
      if (this.status === "AUTH_FAILED" || this.status === "DISCONNECTED" || this.status === "OFFLINE") {
        this.reconnect();
      }
    }
  }

  public getUrl(): string {
    return this.wsUrl;
  }

  public getStatus(): ConnectionStatus {
    return this.status;
  }

  public getSystemState(): SystemState {
    return this.systemState;
  }

  public connect(): void {
    // Prevent duplicate connection attempts if already active or connecting
    if (this.ws) {
      if (this.ws.readyState === WebSocket.OPEN) {
        return;
      }
      if (this.ws.readyState === WebSocket.CONNECTING) {
        return;
      }
    }

    this.isExplicitDisconnect = false;
    this.connectAttempts += 1;
    if (this.connectAttempts > 1 && this.status !== "CONNECTED") {
      this.updateStatus("RECONNECTING");
    } else if (this.status !== "CONNECTED") {
      this.updateStatus("CONNECTING");
    }

    if (this.reconnectTimeout) {
      clearTimeout(this.reconnectTimeout);
      this.reconnectTimeout = null;
    }

    const token = this.sessionToken || getApiSessionToken();
    if (!token) {
      // Never spam /ws with missing token — wait for fresh bootstrap exchange.
      this.updateStatus("AUTH_FAILED");
      return;
    }
    const params = new URLSearchParams();
    params.set("client_role", "dashboard");
    params.set("token", token);
    const targetUrl = `${this.wsUrl}${this.wsUrl.includes("?") ? "&" : "?"}${params.toString()}`;

    try {
      const socket = new WebSocket(targetUrl);
      socket.binaryType = "arraybuffer";
      this.ws = socket;

      socket.onopen = () => {
        if (this.ws !== socket) return;
        this.updateStatus("CONNECTED");
        this.backoffDelay = 1000;
        this.connectAttempts = 0;

        // Send CLIENT_READY handshake to notify server frontend is mounted
        try {
          this.ws.send(JSON.stringify({ type: "CLIENT_READY" }));
        } catch (e) {
          console.warn("[WebSocketService] Failed to send CLIENT_READY:", e);
        }

        // Heartbeat ping every 10s
        if (this.heartbeatInterval) clearInterval(this.heartbeatInterval);
        this.heartbeatInterval = setInterval(() => {
          if (this.ws && this.ws.readyState === WebSocket.OPEN) {
            this.ws.send(JSON.stringify({ type: "PING" }));
          }
        }, 10000);
      };

      socket.onmessage = (event: MessageEvent) => {
        if (this.ws !== socket) return;

        // Handle binary WebSocket frames (e.g. SAM2 audio egress chunks)
        if (event.data instanceof ArrayBuffer) {
          this.binaryListeners.forEach((listener) => {
            try {
              listener(event.data);
            } catch (err) {
              console.error("[WebSocketService] Binary listener error:", err);
            }
          });
          return;
        }

        try {
          const parsed: WebSocketEventMessage = JSON.parse(event.data);

          if (
            parsed.type === "INITIAL_STATE" ||
            parsed.type === "INITIAL_SNAPSHOT" ||
            (typeof parsed.type === "string" && parsed.type.startsWith("state:"))
          ) {
            const rawCandidate = parsed.system_state ?? parsed.state;
            const candidateStr = rawCandidate ? String(rawCandidate) : "";
            if (candidateStr && candidateStr !== "SESSION_STATE_CHANGED") {
              const candidateState = candidateStr as SystemState;
              this.systemState = candidateState;
              this.stateListeners.forEach((listener) => {
                try {
                  listener(candidateState);
                } catch (err) {
                  console.error("[WebSocketService] State listener error:", err);
                }
              });
            }
          }

          this.messageListeners.forEach((listener) => {
            try {
              listener(parsed);
            } catch (err) {
              console.error("[WebSocketService] Message listener error:", err);
            }
          });
        } catch (err) {
          console.warn("[WebSocketService] Error parsing event message:", err);
        }
      };

      socket.onclose = (event: CloseEvent) => {
        if (this.ws !== socket) return;

        if (this.heartbeatInterval) {
          clearInterval(this.heartbeatInterval);
          this.heartbeatInterval = null;
        }

        if (event.code === 4001) {
          this.sessionToken = null;
          try { window.sessionStorage.removeItem("sam_dash_token"); } catch {}
          this.updateStatus("AUTH_FAILED");
          // Do not aggressive-loop reconnect on 4001 until token changes
          return;
        }

        if (this.isExplicitDisconnect) {
          this.updateStatus("DISCONNECTED");
          return;
        }

        this.updateStatus("OFFLINE");

        // Exponential backoff reconnect up to 10 seconds
        const delay = Math.min(this.backoffDelay * 1.5, 10000);
        this.backoffDelay = delay;
        this.reconnectTimeout = setTimeout(() => {
          this.connect();
        }, delay);
      };

      socket.onerror = (err) => {
        if (this.ws !== socket) return;
        console.warn("[WebSocketService] Socket error:", err);
      };
    } catch (e) {
      this.updateStatus("ERROR");
      if (!this.isExplicitDisconnect) {
        this.reconnectTimeout = setTimeout(() => {
          this.connect();
        }, 2000);
      }
    }
  }

  public disconnect(): void {
    this.isExplicitDisconnect = true;
    if (this.reconnectTimeout) {
      clearTimeout(this.reconnectTimeout);
      this.reconnectTimeout = null;
    }
    if (this.heartbeatInterval) {
      clearInterval(this.heartbeatInterval);
      this.heartbeatInterval = null;
    }
    if (this.ws) {
      const sock = this.ws;
      this.ws = null;
      try {
        sock.close();
      } catch (e) {
        // Ignore close errors
      }
    }
    this.updateStatus("DISCONNECTED");
  }

  public reconnect(): void {
    this.disconnect();
    this.connect();
  }

  public sendMessage(msg: Record<string, any>): boolean {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(msg));
      return true;
    }
    return false;
  }

  public sendBinary(data: ArrayBuffer | ArrayBufferView): boolean {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(data);
      return true;
    }
    return false;
  }

  public subscribeMessages(listener: MessageListener): () => void {
    this.messageListeners.add(listener);
    return () => {
      this.messageListeners.delete(listener);
    };
  }

  public subscribeBinary(listener: BinaryListener): () => void {
    this.binaryListeners.add(listener);
    return () => {
      this.binaryListeners.delete(listener);
    };
  }

  public subscribeStatus(listener: StatusListener): () => void {
    this.statusListeners.add(listener);
    listener(this.status);
    return () => {
      this.statusListeners.delete(listener);
    };
  }

  public subscribeState(listener: StateListener): () => void {
    this.stateListeners.add(listener);
    listener(this.systemState);
    return () => {
      this.stateListeners.delete(listener);
    };
  }

  private updateStatus(newStatus: ConnectionStatus): void {
    if (this.status !== newStatus) {
      this.status = newStatus;
      this.statusListeners.forEach((listener) => {
        try {
          listener(newStatus);
        } catch (err) {
          console.error("[WebSocketService] Status listener error:", err);
        }
      });
    }
  }
}

export const webSocketService = WebSocketService.getInstance();
