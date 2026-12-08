import { useEffect, useState, useCallback, useRef } from "react";
import { ConnectionStatus, WebSocketEventMessage, SystemState } from "../types/events";
import { webSocketService } from "../services/websocketService";

export function setWsUrl(url: string) {
  webSocketService.setUrl(url);
}

export function getWsUrl(): string {
  return webSocketService.getUrl();
}

export function useWebSocket(onMessage?: (msg: WebSocketEventMessage) => void) {
  const [status, setStatus] = useState<ConnectionStatus>(() => webSocketService.getStatus());
  const [systemState, setSystemState] = useState<SystemState>(() => webSocketService.getSystemState());
  const onMessageRef = useRef(onMessage);

  useEffect(() => {
    onMessageRef.current = onMessage;
  }, [onMessage]);

  useEffect(() => {
    // Subscribe to status and system state updates from singleton
    const unsubStatus = webSocketService.subscribeStatus(setStatus);
    const unsubState = webSocketService.subscribeState(setSystemState);

    // Subscribe to incoming messages
    const unsubMessage = webSocketService.subscribeMessages((msg) => {
      if (onMessageRef.current) {
        onMessageRef.current(msg);
      }
    });

    // Ensure connection is active
    webSocketService.connect();

    return () => {
      unsubStatus();
      unsubState();
      unsubMessage();
    };
  }, []);

  const sendMessage = useCallback((msg: Record<string, any>) => {
    return webSocketService.sendMessage(msg);
  }, []);

  const reconnect = useCallback(() => {
    webSocketService.reconnect();
  }, []);

  return {
    status,
    systemState,
    sendMessage,
    reconnect,
  };
}
