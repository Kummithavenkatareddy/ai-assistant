import React, { useState, useCallback, useEffect, useMemo } from "react";
import { Header } from "./components/common/Header";
import { MessageList } from "./components/conversation/MessageList";
import { PromptInput } from "./components/conversation/PromptInput";
import { ApprovalCard } from "./components/approvals/ApprovalCard";
import {
  BrowserInteractionCard,
  BrowserPendingInteraction,
} from "./components/approvals/BrowserInteractionCard";
import { ActivityTimeline } from "./components/timeline/ActivityTimeline";
import { SystemDiagnostics } from "./components/diagnostics/SystemDiagnostics";
import { TaskList } from "./components/tasks/TaskList";
import { TaskDetailModal } from "./components/tasks/TaskDetailModal";
import { AgentsView } from "./components/agents/AgentsView";
import { FilesView } from "./components/files/FilesView";
import { SettingsView } from "./components/settings/SettingsView";
import type { VoiceState } from "./components/voice/VoiceOrb";
import { OperationalOrb } from "./components/voice/OperationalOrb";
import { selectOrbPresentation } from "./state/orbPresentation";
import { useTaskActivity } from "./hooks/useTaskActivity";
import { ParticleBackground } from "./components/visual/ParticleBackground";
import { reconcileApprovalsOnSupersession } from "./state/approvalState";
import { useWebSocket } from "./hooks/useWebSocket";
import { UserEventPayload, WebSocketEventMessage } from "./types/events";
import { PendingApproval } from "./types/approvals";
import {
  fetchPendingApprovals,
  fetchPendingBrowserInteractions,
  resolveBrowserInteraction,
  fetchSafetyStatus,
  triggerEmergencyStop,
  resetSafetyLatch,
  ensureApiReady,
  scopeFiles,
  getFileMetadata,
} from "./services/api";
import { openNativeFileDialog } from "./services/tauriBridge";
import { audioInputManager, AudioInputLifecycleState, AudioInputError } from "./services/audio/AudioInputManager";
import { audioPlaybackManager, PlaybackState } from "./services/audio/AudioPlaybackManager";
import { webSocketService } from "./services/websocketService";
import {
  MessageSquare,
  Activity,
  X,
  Send,
  ShieldAlert,
  Mic,
  MicOff,
  Paperclip,
  Loader2,
} from "lucide-react";

interface DockAttachment {
  name: string;
  path: string;
  sizeBytes?: number;
  scoped?: boolean;
  rejectedReason?: string;
}

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<string>("SAM");
  const [events, setEvents] = useState<UserEventPayload[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<PendingApproval[]>([]);
  const [browserInteractions, setBrowserInteractions] = useState<BrowserPendingInteraction[]>([]);
  const [safetyState, setSafetyState] = useState<string>("normal");
  const [isResolving, setIsResolving] = useState<boolean>(false);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [taskRefreshTrigger, setTaskRefreshTrigger] = useState<number>(0);

  // Audio Telemetry levels (Direct hardware/analyser driven)
  const [voiceSessionState, setVoiceSessionState] = useState<string>("IDLE");

  // Frontend Microphone & Audio State (Client-Owned)
  const [micLifecycle, setMicLifecycle] = useState<AudioInputLifecycleState>("PERMISSION_REQUIRED");
  const [micError, setMicError] = useState<AudioInputError>(null);
  const [playbackState, setPlaybackState] = useState<PlaybackState>("IDLE");
  const [isMicListening, setIsMicListening] = useState<boolean>(false);
  const [isMicToggling, setIsMicToggling] = useState<boolean>(false);
  const [, setMicDeviceName] = useState<string>("Microphone (Client Owned)");
  const [voiceReadiness, setVoiceReadiness] = useState<WebSocketEventMessage["voice_readiness"] | null>(null);
  const [isConvModelPreparing, setIsConvModelPreparing] = useState<boolean>(false);
  const [speechDetected, setSpeechDetected] = useState<boolean>(false);
  const [uncertainTranscript, setUncertainTranscript] = useState<boolean>(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const runtimeInstanceIdRef = React.useRef<string | null>(null);
  const autoMicStartedRef = React.useRef<boolean>(false);

  // Collapsible Conversation Panel & Drawer Tab State
  const [isChatOpen, setIsChatOpen] = useState<boolean>(false);
  const [drawerTab, setDrawerTab] = useState<"CHAT" | "TIMELINE">("CHAT");
  const [dockInputText, setDockInputText] = useState<string>("");
  const [dockAttachments, setDockAttachments] = useState<DockAttachment[]>([]);

  // Poll for existing pending approvals, browser interactions & safety status on mount
  const checkPendingApprovals = useCallback(async () => {
    try {
      const [pending, browserPending, safetyRes] = await Promise.all([
        fetchPendingApprovals(),
        fetchPendingBrowserInteractions().catch(() => ({ interactions: [] })),
        fetchSafetyStatus().catch(() => null),
      ]);
      setPendingApprovals(pending);
      if (Array.isArray(browserPending?.interactions)) {
        setBrowserInteractions(browserPending.interactions);
      }
      if (safetyRes?.status?.state) {
        setSafetyState(String(safetyRes.status.state));
      }
    } catch {
      // Backend may be starting
    }
  }, []);

  const handleEmergencyStop = useCallback(async () => {
    try {
      const res = await triggerEmergencyStop("Emergency stop triggered from header button");
      if (res?.state) setSafetyState(res.state);
    } catch {
      // Keep UI responsive; polling reconciles state
    }
  }, []);

  const handleSafetyReset = useCallback(async () => {
    try {
      const res = await resetSafetyLatch("User clicked safety reset in desktop header");
      if (res?.state) setSafetyState(res.state);
    } catch {
      // Ignore if rejected
    }
  }, []);

  useEffect(() => {
    async function init() {
      await ensureApiReady();
      checkPendingApprovals();
    }
    init();
    const interval = setInterval(checkPendingApprovals, 4000);
    return () => clearInterval(interval);
  }, [checkPendingApprovals]);

  // Audio Subsystem Subscriptions (Frontend Hardware Ownership)
  useEffect(() => {
    // 1. Microphone state & telemetry
    const unsubMicState = audioInputManager.subscribeState((st, err) => {
      setMicLifecycle(st);
      setMicError(err);
      setIsMicListening(st === "LISTENING" && !audioInputManager.isListeningMuted());
    });

    // 2. Playback state & telemetry
    const unsubPlaybackState = audioPlaybackManager.subscribeState((st) => {
      setPlaybackState(st);
    });

    // 3. WebSocket Binary Audio Egress Handler (SAM2 chunks from Kokoro)
    const unsubWsBinary = webSocketService.subscribeBinary((buffer) => {
      audioPlaybackManager.handleBinaryChunk(buffer);
    });

    // Enumerate input devices
    audioInputManager.enumerateDevices().then((devices) => {
      if (devices.length > 0 && devices[0].label) {
        setMicDeviceName(devices[0].label);
      }
    });

    return () => {
      unsubMicState();
      unsubPlaybackState();
      unsubWsBinary();
    };
  }, []);

  // Global Keyboard Shortcuts (Esc to close chat, Ctrl+K to toggle chat)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && isChatOpen) {
        setIsChatOpen(false);
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setIsChatOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isChatOpen]);

  const handleWebSocketMessage = useCallback((msg: WebSocketEventMessage) => {
    // 1. Audio telemetry & voice lifecycle events from backend
    if (msg.type === "AUDIO_LEVEL") {
      if ((msg.source || "MIC") === "MIC" && typeof msg.is_speech === "boolean") {
        setSpeechDetected(Boolean(msg.is_speech));
      }
      return;
    }

    if (msg.type === "SESSION_STATE_CHANGED") {
      const msgStateStr = msg.state ? String(msg.state) : "";
      const candidate = msg.data?.state || (msgStateStr && msgStateStr !== "SESSION_STATE_CHANGED" ? msgStateStr : undefined);
      const st = String(candidate || "IDLE");
      setVoiceSessionState(st);
      if (st === "IDLE" || st === "SPEAKING" || st === "ACTIVE_LISTENING" || st === "WAITING_FOR_USER") {
        setIsConvModelPreparing(false);
      }
      if (st !== "ACTIVE_LISTENING" && st !== "WAITING_FOR_USER") {
        setSpeechDetected(false);
      }
      if (st === "TRANSCRIBING" || st === "PROCESSING" || st === "IDLE") {
        setUncertainTranscript(false);
      }
      if (st !== "ERROR") {
        setVoiceError(null);
      }
      return;
    }

    if (msg.type === "WAKE_WORD_DETECTED" || msg.type === "WAKE_CONFIRMED") {
      setVoiceSessionState("ACTIVATING");
      setUncertainTranscript(false);
      setVoiceError(null);
      return;
    }

    if (msg.type === "LOCAL_CONVERSATION_MODEL_INITIALIZING" || msg.type === "LAYA_MODEL_LOAD_STARTED") {
      setIsConvModelPreparing(true);
      return;
    }

    if (
      msg.type === "LOCAL_CONVERSATION_MODEL_READY" ||
      msg.type === "LOCAL_CONVERSATION_MODEL_FAILED" ||
      msg.type === "LAYA_MODEL_LOAD_COMPLETED" ||
      msg.type === "CHAT_REASONING_COMPLETED"
    ) {
      setIsConvModelPreparing(false);
      return;
    }

    if (msg.type === "TRANSCRIPT_UNCERTAIN") {
      setUncertainTranscript(true);
      return;
    }

    if (msg.type === "VOICE_RECOVERABLE_ERROR") {
      setVoiceError(String(msg.data?.reason || "Voice input interrupted"));
      return;
    }

    // TTS audio egress events
    if (msg.type === "TTS_AUDIO_START") {
      const reqId = msg.request_id || msg.data?.request_id || "";
      const sr = msg.sample_rate || msg.data?.sample_rate || 24000;
      const ch = msg.channels || msg.data?.channels || 1;
      const respGen = msg.response_generation ?? msg.data?.response_generation ?? null;
      const sessId = msg.session_id || msg.data?.session_id || undefined;
      const turnId = msg.turn_id || msg.data?.turn_id || undefined;
      audioPlaybackManager.onTtsStart(reqId, sr, ch, {
        sessionId: sessId,
        turnId,
        responseGeneration: respGen,
      });
      return;
    }

    if (msg.type === "TTS_AUDIO_END") {
      const reqId = msg.request_id || msg.data?.request_id || "";
      audioPlaybackManager.onTtsEnd(reqId);
      return;
    }

    if (
      msg.type === "TTS_AUDIO_CANCEL" ||
      msg.type === "VOICE_BARGE_IN_DETECTED" ||
      msg.type === "VOICE_RESPONSE_INTERRUPTED"
    ) {
      const reqId = msg.request_id || msg.data?.request_id || undefined;
      const respGen = msg.response_generation ?? msg.data?.response_generation ?? null;
      const sessId = msg.session_id || msg.data?.session_id || undefined;
      const turnId = msg.turn_id || msg.data?.turn_id || undefined;
      audioPlaybackManager.stopPlayback("INTERRUPTED", reqId, {
        sessionId: sessId,
        turnId,
        responseGeneration: respGen,
      });
      if (msg.type === "VOICE_BARGE_IN_DETECTED") {
        setVoiceSessionState("TRANSCRIBING");
        setIsConvModelPreparing(false);
      }
      return;
    }

    if (msg.type === "AUDIO_SESSION_READY") {
      const sessId = msg.session_id || msg.data?.session_id || "";
      audioInputManager.setSessionId(sessId);
      audioPlaybackManager.setSessionId(sessId);
      return;
    }

    if (msg.type === "INITIAL_STATE" || msg.type === "SYNC_REQUIRED") {
      // Reconcile backend state after connection, reconnect, or event-bus overflow.
      setTaskRefreshTrigger((prev) => prev + 1);
      checkPendingApprovals();
      if (msg.mic_status) {
        if (msg.mic_status.device_name) {
          setMicDeviceName(msg.mic_status.device_name);
        }
      }
      if (msg.voice_state || msg.voice_readiness?.voice_state) {
        setVoiceSessionState(String(msg.voice_state || msg.voice_readiness?.voice_state));
      }
      if (msg.voice_readiness) {
        setVoiceReadiness(msg.voice_readiness);
      }
      return;
    }

    if (msg.type === "INITIAL_SNAPSHOT") {
      const nextRuntimeId = msg.runtime_instance_id || null;
      const runtimeChanged =
        nextRuntimeId !== null &&
        runtimeInstanceIdRef.current !== null &&
        runtimeInstanceIdRef.current !== nextRuntimeId;
      if (nextRuntimeId) {
        runtimeInstanceIdRef.current = nextRuntimeId;
      }
      if (runtimeChanged) {
        audioPlaybackManager.resetForReconnect();
      }
      audioInputManager.resetForReconnect(msg.session_id || undefined);
      if (msg.session_id) {
        audioPlaybackManager.setSessionId(msg.session_id);
      }
      if (msg.mic_status) {
        if (msg.mic_status.device_name) {
          setMicDeviceName(msg.mic_status.device_name);
        }
      }
      if (msg.voice_state || msg.voice_readiness?.voice_state) {
        setVoiceSessionState(String(msg.voice_state || msg.voice_readiness?.voice_state));
      }
      if (msg.voice_readiness) {
        setVoiceReadiness(msg.voice_readiness);
      }
      if (Array.isArray(msg.conversation) && msg.conversation.length > 0) {
        setEvents((prev) => {
          const existingIds = new Set(prev.map((e) => e.event_id).filter(Boolean));
          const hasStartupGreeting = prev.some(
            (e) => e.type === "SAM_RESPONSE" && e.metadata?.is_greeting
          );
          const snapshotItems: UserEventPayload[] = [];
          for (const item of msg.conversation || []) {
            const evId = item.event_id || item.id;
            const subType = item.sub_type || item.type || "SAM_RESPONSE";
            const content = item.content || item.text || "";
            const isGreetingItem =
              Boolean(item.metadata?.is_greeting) ||
              (subType === "SAM_RESPONSE" &&
                snapshotItems.some((s) => s.type === "SAM_RESPONSE" && s.content.trim() === content.trim()));
            if (isGreetingItem && hasStartupGreeting) {
              continue;
            }
            if (!evId || !existingIds.has(evId)) {
              if (evId) existingIds.add(evId);
              if (
                subType === "SAM_RESPONSE" &&
                snapshotItems.some((s) => s.type === "SAM_RESPONSE" && s.content.trim() === content.trim())
              ) {
                continue;
              }
              snapshotItems.push({
                event_id: evId,
                task_id: item.task_id,
                agent_id: item.agent_id,
                tool_name: item.tool_name,
                attempt_id: item.attempt_id,
                type: subType,
                content,
                timestamp: item.timestamp || Date.now() / 1000,
                time_str: item.time_str || new Date().toLocaleTimeString(),
                metadata: item.metadata || {},
              });
            }
          }
          if (snapshotItems.length === 0) return prev;
          return [...snapshotItems, ...prev.filter((p) => !snapshotItems.some((si) => si.event_id === p.event_id))];
        });
      }
      if (Array.isArray(msg.pending_approvals)) {
        setPendingApprovals(msg.pending_approvals);
      }
      if (Array.isArray(msg.browser_interactions)) {
        setBrowserInteractions(msg.browser_interactions);
      }
      return;
    }

    if (msg.type === "BROWSER_PROFILE_SELECTION_REQUIRED" || msg.type === "BROWSER_INTERACTION_REQUIRED") {
      const data = msg.data || msg;
      const qType = String(
        data.question_type ||
          (msg.type === "BROWSER_PROFILE_SELECTION_REQUIRED" ? "PROFILE_SELECTION" : "HUMAN_VERIFICATION")
      );
      const item: BrowserPendingInteraction = {
        interaction_id: String(data.interaction_id || data.task_id || `pi_${Date.now()}`),
        task_id: String(data.task_id || msg.task_id || ""),
        question_type: qType,
        question: String(
          data.question ||
            (qType === "PROFILE_SELECTION"
              ? "Multiple browser profiles exist. Choose an automation profile to continue."
              : "Complete the required browser action in Chrome, then click Completed & Resume.")
        ),
        candidates: Array.isArray(data.candidates) ? data.candidates : [],
        metadata: {
          url: data.url,
          title: data.title,
          profile_id: data.profile_id,
          browser_task_id: data.browser_task_id,
        },
      };
      setBrowserInteractions((prev) =>
        prev.some((b) => b.interaction_id === item.interaction_id) ? prev : [...prev, item]
      );
      return;
    }

    if (msg.type === "BROWSER_INTERACTION_RESOLVED") {
      const resolvedId = String(msg.interaction_id || msg.task_id || "");
      setBrowserInteractions((prev) =>
        prev.filter((b) => b.interaction_id !== resolvedId && b.task_id !== resolvedId)
      );
      setIsResolving(false);
      checkPendingApprovals();
      return;
    }

    if (msg.type === "MIC_STATUS_CHANGED") {
      setIsMicToggling(false);
      if (msg.device_name) {
        setMicDeviceName(msg.device_name);
      }
      if (typeof msg.listening === "boolean") {
        audioInputManager.syncMutedFromBackend(!msg.listening);
      }
      return;
    }

    if (msg.type === "USER_EVENT") {
      const userPayload: UserEventPayload = {
        event_id: msg.event_id,
        task_id: msg.task_id,
        agent_id: msg.agent_id,
        tool_name: msg.tool_name,
        attempt_id: msg.attempt_id,
        type: msg.sub_type || "SAM_RESPONSE",
        content: msg.content || "",
        timestamp: msg.timestamp || Date.now() / 1000,
        time_str: msg.time_str || new Date().toLocaleTimeString(),
        metadata: msg.metadata || {},
      };

      setEvents((prev) => {
        // Reconcile optimistic user message with backend confirmation
        if (userPayload.type === "USER_MESSAGE") {
          const clientMsgId =
            userPayload.metadata?.client_message_id ||
            msg.client_message_id ||
            (msg.data && msg.data.client_message_id);

          const matchIdx = prev.findIndex((e) => {
            if (e.type !== "USER_MESSAGE") return false;
            if (clientMsgId && e.metadata?.client_message_id === clientMsgId) return true;
            if (
              e.metadata?.isOptimistic &&
              e.content.trim() === userPayload.content.trim() &&
              Math.abs(e.timestamp - userPayload.timestamp) < 15
            ) {
              return true;
            }
            return false;
          });

          if (matchIdx !== -1) {
            const updated = [...prev];
            updated[matchIdx] = {
              ...updated[matchIdx],
              ...userPayload,
              metadata: {
                ...updated[matchIdx].metadata,
                ...userPayload.metadata,
                isOptimistic: false,
              },
            };
            return updated;
          }
        }

        // Strict event_id deduplication
        if (userPayload.event_id && prev.some((e) => e.event_id === userPayload.event_id)) {
          return prev;
        }

        // Prevent duplicate assistant responses (including startup greeting re-emissions)
        if (userPayload.type === "SAM_RESPONSE") {
          const isGreetingPayload = Boolean(userPayload.metadata?.is_greeting);
          const isDup = prev.some(
            (e) =>
              e.type === "SAM_RESPONSE" &&
              e.content.trim() === userPayload.content.trim() &&
              (isGreetingPayload || Boolean(e.metadata?.is_greeting) || Math.abs(e.timestamp - userPayload.timestamp) < 10)
          );
          if (isDup) return prev;
        }

        return [...prev, userPayload];
      });

      // If event requires confirmation, update pending approvals
      if (userPayload.type === "CONFIRMATION_REQUIRED") {
        const confMeta = userPayload.metadata || {};
        const approvalItem: PendingApproval = {
          approval_id: confMeta.approval_id || confMeta.confirmation_id || msg.event_id || `appr_${Date.now()}`,
          confirmation_id: confMeta.confirmation_id,
          task_id: confMeta.goal_id || msg.task_id,
          parent_task_id: confMeta.parent_task_id || null,
          step_id: confMeta.step_id || null,
          plan_id: confMeta.plan_id || null,
          plan_version: confMeta.plan_version || null,
          tool_name: confMeta.action || msg.tool_name || "system.action",
          operation: confMeta.action?.split(".").pop() || "execute",
          arguments: confMeta.arguments || {},
          human_preview_text: userPayload.content,
          risk_level: confMeta.risk_level || "CONFIRMATION_REQUIRED",
          status: "PENDING",
          created_at_utc: new Date().toISOString(),
        };

        setPendingApprovals((prev) => {
          if (prev.some((p) => p.approval_id === approvalItem.approval_id)) return prev;
          return [...prev, approvalItem];
        });
        setTaskRefreshTrigger((prev) => prev + 1);
      }
    } else if (msg.type === "APPROVAL_RESOLVED") {
      const resolvedId = msg.data?.approval_id || msg.approval_id || msg.data?.confirmation_id || msg.confirmation_id;
      setPendingApprovals((prev) =>
        prev.filter((p) => p.approval_id !== resolvedId && p.confirmation_id !== resolvedId)
      );
      setIsResolving(false);
      checkPendingApprovals();
      setTaskRefreshTrigger((prev) => prev + 1);
    } else if (msg.type === "APPROVAL_ERROR") {
      const failedId = msg.approval_id || msg.data?.approval_id;
      setIsResolving(false);
      if (failedId) {
        setPendingApprovals((prev) =>
          prev.map((p) =>
            p.approval_id === failedId
              ? { ...p, status: "PENDING", resolvingDecision: undefined, reason: msg.message }
              : p
          )
        );
      }
      checkPendingApprovals();
      setTaskRefreshTrigger((prev) => prev + 1);
    } else if (
      msg.type === "ORCHESTRATOR_APPROVAL_INVALIDATED" ||
      msg.type === "APPROVAL_REVOKED" ||
      msg.type === "ORCHESTRATOR_PLAN_SUPERSEDED" ||
      msg.type === "ORCHESTRATOR_PLAN_ACTIVATED"
    ) {
      const payload = (msg.data || {}) as Record<string, any>;
      const revokedIds: string[] = Array.isArray(payload.revoked_approval_ids)
        ? payload.revoked_approval_ids.map(String)
        : payload.approval_id
          ? [String(payload.approval_id)]
          : [];
      const supersededPlanId =
        payload.superseded_plan_id ||
        (msg.type === "ORCHESTRATOR_APPROVAL_INVALIDATED" ? payload.plan_id : null) ||
        null;
      const parentTaskId = payload.parent_task_id || msg.task_id || null;
      const activePlanVersion =
        typeof payload.version === "number"
          ? payload.version
          : typeof payload.new_plan_version === "number"
            ? payload.new_plan_version
            : null;
      setPendingApprovals((prev) =>
        reconcileApprovalsOnSupersession(prev, {
          revokedApprovalIds: revokedIds,
          supersededPlanId,
          parentTaskId,
          activePlanVersion,
        })
      );
      checkPendingApprovals();
      setTaskRefreshTrigger((prev) => prev + 1);
    } else if (
      msg.type.startsWith("TASK_") ||
      msg.type.startsWith("TOOL_") ||
      msg.type.startsWith("PLAN") ||
      msg.type.startsWith("ORCHESTRATOR_") ||
      msg.type.startsWith("VERIF") ||
      msg.type.startsWith("EXECUTION_") ||
      msg.type === "COMMAND_ACCEPTED" ||
      msg.type === "ACTION_IN_PROGRESS" ||
      msg.type === "WAITING_APPROVAL" ||
      msg.type === "OUTCOME_UNKNOWN" ||
      msg.type === "SUBMITTED" ||
      msg.type === "QUEUED"
    ) {
      const summaryText =
        msg.data?.command ||
        msg.data?.text ||
        msg.data?.result ||
        msg.data?.error ||
        msg.data?.reason ||
        `${msg.type} triggered`;

      const timelinePayload: UserEventPayload = {
        event_id: msg.event_id,
        task_id: msg.task_id,
        agent_id: msg.agent_id,
        tool_name: msg.tool_name,
        attempt_id: msg.attempt_id,
        type: (msg.type as any) || "TASK_PROGRESS",
        content: String(summaryText),
        timestamp: msg.timestamp || Date.now() / 1000,
        time_str: msg.time_str || new Date().toLocaleTimeString(),
        metadata: msg.data || {},
      };

      setEvents((prev) => {
        if (timelinePayload.event_id && prev.some((e) => e.event_id === timelinePayload.event_id)) {
          return prev;
        }
        return [...prev, timelinePayload];
      });
      setTaskRefreshTrigger((prev) => prev + 1);
    }
  }, []);

  const { status, systemState, sendMessage } = useWebSocket(handleWebSocketMessage);

  // Resume capture automatically on load/refresh when mic permission is already granted
  useEffect(() => {
    if (
      status === "CONNECTED" &&
      micLifecycle === "READY" &&
      !autoMicStartedRef.current &&
      !audioInputManager.isListeningMuted()
    ) {
      autoMicStartedRef.current = true;
      audioInputManager.startListening().catch(() => {});
    }
  }, [status, micLifecycle]);

  const handleSendPrompt = (text: string, attachments: string[]) => {
    const clientMsgId = `msg_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;
    // Optimistic user bubble
    const userMsg: UserEventPayload = {
      event_id: clientMsgId,
      type: "USER_MESSAGE",
      content: text,
      timestamp: Date.now() / 1000,
      time_str: new Date().toLocaleTimeString(),
      metadata: { attachments, client_message_id: clientMsgId, isOptimistic: true },
    };
    setEvents((prev) => [...prev, userMsg]);

    // Send over WebSocket to UnifiedInputPipeline
    sendMessage({
      type: "SUBMIT_COMMAND",
      text,
      client_message_id: clientMsgId,
      metadata: {
        source: "REACT_DESKTOP",
        client_message_id: clientMsgId,
        attachments,
      },
    });
  };

  const handleToggleMic = useCallback(async () => {
    if (isMicToggling) return;
    setIsMicToggling(true);
    await audioPlaybackManager.unlockAudio();

    try {
      const cur = audioInputManager.getState();
      if (cur === "PERMISSION_REQUIRED" || cur === "UNINITIALIZED") {
        const granted = await audioInputManager.requestPermission();
        if (granted) {
          await audioInputManager.startListening();
        }
      } else if (cur === "READY" || cur === "STOPPED") {
        await audioInputManager.startListening();
      } else if (cur === "LISTENING") {
        audioInputManager.toggleMute();
      }
    } catch (err) {
      console.error("[App] handleToggleMic error:", err);
    } finally {
      setIsMicToggling(false);
    }
  }, [isMicToggling]);

  const handleDockAttach = async () => {
    try {
      const selected = await openNativeFileDialog(true);
      if (selected.length === 0) return;

      try {
        const scopeRes = await scopeFiles({
          paths: selected.map((s) => s.path),
          scopes: ["READ"],
        });

        const rejectedMap = new Map(scopeRes.rejected.map((r) => [r.path, r.reason]));

        const enriched: DockAttachment[] = await Promise.all(
          selected.map(async (file) => {
            const rejectedReason = rejectedMap.get(file.path);
            if (rejectedReason) {
              return { ...file, rejectedReason, scoped: false };
            }
            let sizeBytes: number | undefined;
            try {
              const meta = await getFileMetadata(file.path);
              sizeBytes = meta.size_bytes;
            } catch {}
            return { ...file, scoped: true, sizeBytes };
          })
        );
        setDockAttachments((prev) => [...prev, ...enriched]);
      } catch {
        setDockAttachments((prev) => [
          ...prev,
          ...selected.map((s) => ({ ...s, scoped: true })),
        ]);
      }
    } catch (err) {
      console.warn("Dock attachment error:", err);
    }
  };

  const handleDockSubmit = () => {
    const clean = dockInputText.trim();
    const validAttachments = dockAttachments.filter((a) => !a.rejectedReason);
    if (!clean && validAttachments.length === 0) return;
    handleSendPrompt(
      clean,
      validAttachments.map((a) => a.path)
    );
    setDockInputText("");
    setDockAttachments([]);
    setIsChatOpen(true);
    setDrawerTab("CHAT");
  };

  const handleResolveApproval = (
    decision: "APPROVED" | "REJECTED",
    approval: PendingApproval
  ) => {
    if (approval.status !== "PENDING") return;
    setIsResolving(true);
    setPendingApprovals((prev) =>
      prev.map((p) =>
        p.approval_id === approval.approval_id
          ? { ...p, status: "SUBMITTED", resolvingDecision: decision }
          : p
      )
    );

    sendMessage({
      type: "RESOLVE_APPROVAL",
      decision,
      approval_id: approval.approval_id,
      confirmation_id: approval.confirmation_id,
      session_id: approval.session_id || undefined,
      parent_task_id: approval.parent_task_id || undefined,
      plan_id: approval.plan_id || undefined,
      plan_version: approval.plan_version || undefined,
      user_id: "desktop_user",
      approved_arguments: approval.arguments,
    });
  };

  const handleResolveBrowserInteraction = async (payload: {
    interaction_id: string;
    task_id: string;
    profile_id?: string;
    remember_preference?: boolean;
    user_response: string;
  }) => {
    setIsResolving(true);
    try {
      await resolveBrowserInteraction(payload);
    } catch {
      sendMessage({
        type: "RESOLVE_BROWSER_INTERACTION",
        ...payload,
      });
    } finally {
      setBrowserInteractions((prev) =>
        prev.filter((b) => b.interaction_id !== payload.interaction_id && b.task_id !== payload.task_id)
      );
      setIsResolving(false);
    }
  };

  // Derive authentic Voice State
  const deriveVoiceState = (): VoiceState => {
    if (status !== "CONNECTED") return "DISCONNECTED";
    if (pendingApprovals.length > 0) return "WAITING_FOR_APPROVAL";
    if (micError || systemState === "ERROR" || voiceSessionState === "ERROR") return "ERROR";
    if (micLifecycle === "REQUESTING_PERMISSION") return "INITIALIZING";
    if (micLifecycle === "PERMISSION_REQUIRED") return "PERMISSION_REQUIRED";
    if (playbackState === "PLAYING" || audioPlaybackManager.isSpeaking()) return "SPEAKING";
    if (voiceSessionState === "ACTIVATING" || voiceSessionState === "WAKE_CONFIRMED") return "WAKE_DETECTED";
    if (
      systemState === "THINKING" ||
      systemState === "BOOT" ||
      voiceSessionState === "TRANSCRIBING" ||
      voiceSessionState === "INPUT_READY" ||
      voiceSessionState === "PROCESSING"
    ) {
      return "PROCESSING";
    }
    if (systemState === "EXECUTING") return "EXECUTING";
    if (systemState === "WAITING_FOR_CONFIRMATION") return "WAITING_FOR_APPROVAL";
    if (audioInputManager.isListeningMuted()) return "MUTED";
    if (micLifecycle === "LISTENING") return "LISTENING";
    return "IDLE";
  };

  const { tasks: activityTasks, synchronized } = useTaskActivity(status === "CONNECTED");
  const micOrbStatus =
    micError || voiceError
      ? "ERROR"
      : micLifecycle === "PERMISSION_REQUIRED"
      ? "PERMISSION_REQUIRED"
      : audioInputManager.isListeningMuted()
      ? "MUTED"
      : micLifecycle === "LISTENING"
      ? "LISTENING"
      : micLifecycle === "STOPPED"
      ? "DISABLED"
      : undefined;

  const orbPresentation = useMemo(() => selectOrbPresentation({
    tasks: activityTasks, connected: status === "CONNECTED", synchronized,
    approvalTaskIds: pendingApprovals.filter(a => a.status === "PENDING").map(a => a.task_id),
    // Root tasks represent user-facing requests; child steps remain visible separately.
    foregroundTaskId: [...activityTasks].filter(t => !t.parent_task_id &&
      !["COMPLETED", "FAILED", "CANCELLED", "EXPIRED", "PARTIALLY_COMPLETED"].includes(t.status))
      .sort((a, b) => b.created_at - a.created_at || a.task_id.localeCompare(b.task_id))[0]?.task_id,
    listening: micLifecycle === "LISTENING" && isMicListening,
    speaking: playbackState === "PLAYING", systemState, voiceState: voiceSessionState,
    micStatus: micOrbStatus,
    modelLoading: isConvModelPreparing,
    speechDetected,
    voiceError: voiceError || (micError ? String(micError) : null),
    uncertainTranscript,
  }), [activityTasks, synchronized, status, pendingApprovals, micLifecycle, isMicListening, playbackState, systemState, voiceSessionState, micOrbStatus, isConvModelPreparing, speechDetected, voiceError, micError, uncertainTranscript]);

  const conversationCount = events.filter((e) =>
    ["USER_MESSAGE", "SAM_RESPONSE"].includes(e.type)
  ).length;

  return (
    <div className="h-screen w-screen flex flex-col bg-graphite-950 text-sam-text-primary overflow-hidden font-sans select-none">
      <Header
        status={status}
        systemState={systemState}
        activeTab={activeTab}
        setActiveTab={setActiveTab}
        pendingApprovalsCount={pendingApprovals.length + browserInteractions.length}
        safetyState={safetyState}
        onEmergencyStop={handleEmergencyStop}
        onSafetyReset={handleSafetyReset}
      />

      {/* Main Tab Views */}
      <main className="flex-1 flex overflow-hidden relative">
        {activeTab === "SAM" && (
          <div className="flex-1 flex overflow-hidden relative w-full h-full">
            {/* Ambient Interactive Particle Field */}
            <ParticleBackground voiceState={deriveVoiceState()} />

            {/* FULL-SCREEN CENTRAL ORB STAGE (Never compressed by drawer) */}
            <div className="w-full h-full flex flex-col items-center justify-between relative p-6 overflow-hidden z-10">
              {/* Prominent Pending Approvals & Browser Interactions Alert Bar */}
              {(pendingApprovals.length > 0 || browserInteractions.length > 0) && (
                <div className="w-full max-w-2xl p-3 bg-status-warning-bg border border-status-warning-border rounded-xl space-y-2 z-10 shadow-lg">
                  <div className="flex items-center justify-between">
                    <span className="text-[11px] font-mono font-bold uppercase tracking-wider text-amber-400 flex items-center gap-1.5">
                      <ShieldAlert className="w-4 h-4 text-amber-400" />
                      Action Required: {pendingApprovals.length + browserInteractions.length} Pending
                    </span>
                    <span className="text-[10px] font-mono text-amber-300">
                      Authoritative Authorization
                    </span>
                  </div>
                  {browserInteractions.map((bItem) => (
                    <BrowserInteractionCard
                      key={bItem.interaction_id}
                      interaction={bItem}
                      onResolve={handleResolveBrowserInteraction}
                      isResolving={isResolving}
                    />
                  ))}
                  {pendingApprovals.map((appr) => (
                    <ApprovalCard
                      key={appr.approval_id}
                      approval={appr}
                      onResolve={handleResolveApproval}
                      isResolving={isResolving}
                    />
                  ))}
                </div>
              )}

              {/* Backend-authoritative operational activity */}
              <div className="flex-1 flex flex-col items-center justify-center relative w-full my-auto overflow-y-auto">
                <OperationalOrb presentation={orbPresentation} onApproval={() => setActiveTab("TASKS")} />
                <div className="mt-4 flex flex-col items-center space-y-1 z-10">
                  <p className="text-[11px] font-mono text-sam-text-muted text-center max-w-md">
                    {status !== "CONNECTED"
                      ? "Connecting to SAM backend services..."
                      : micLifecycle === "PERMISSION_REQUIRED"
                      ? "Microphone access required for voice interaction. Click the mic button below to enable."
                      : isMicListening && voiceReadiness?.wakeword_ready === false
                      ? "Microphone listening (wakeword model initializing or unavailable)."
                      : isMicListening && audioInputManager.getCaptureDiagnostics().isVirtualDevice
                      ? "Virtual microphone detected — select your physical microphone in Settings."
                      : isConvModelPreparing
                      ? "Preparing local conversational model..."
                      : uncertainTranscript
                      ? "Could not clearly hear that — please repeat your request."
                      : voiceSessionState === "ACTIVATING"
                      ? "Wakeword detected — activating listening..."
                      : [
                          "ACTIVE_LISTENING",
                          "WAITING_FOR_USER",
                          "SPEECH_DETECTED",
                          "TRANSCRIBING",
                          "INPUT_READY",
                          "PROCESSING",
                          "SPEAKING",
                          "INTERRUPTING",
                        ].includes(voiceSessionState)
                      ? "Continuous conversation active — speak naturally without repeating wakeword"
                      : isMicListening
                      ? 'Say "hey sam" or use the controls below to interact'
                      : "Microphone is muted. Click mic button to enable voice listening."}
                  </p>
                </div>
              </div>

              {/* Bottom Dock & Interaction Controls */}
              <div className="w-full max-w-2xl flex flex-col gap-2 pt-2 z-10">
                {/* Pending Attachment Chips Preview */}
                {dockAttachments.length > 0 && (
                  <div className="flex flex-wrap gap-2 px-1">
                    {dockAttachments.map((att, idx) => (
                      <div
                        key={att.path + idx}
                        className={`flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-mono border ${
                          att.rejectedReason
                            ? "bg-rose-950/60 border-rose-800/80 text-rose-300"
                            : "bg-graphite-900 border-graphite-700 text-sam-text-secondary"
                        }`}
                      >
                        <Paperclip className="w-3 h-3 text-muted-blue-400" />
                        <span className="truncate max-w-[160px]">{att.name}</span>
                        <button
                          onClick={() => setDockAttachments((prev) => prev.filter((_, i) => i !== idx))}
                          className="p-0.5 hover:text-sam-text-primary text-sam-text-muted transition-colors"
                          title="Remove attachment"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                {/* Composer Row */}
                <div className="w-full flex items-center gap-2">
                  <div className="flex-1 flex items-center bg-graphite-900 border border-graphite-700 rounded-xl px-2.5 py-1.5 focus-within:border-muted-blue-500 shadow-lg transition-colors gap-2">
                    {/* Attachment Button */}
                    <button
                      onClick={handleDockAttach}
                      disabled={status !== "CONNECTED"}
                      className="p-1 rounded text-sam-text-muted hover:text-muted-blue-300 disabled:opacity-30 transition-colors"
                      title="Attach files (native file picker with automatic scoping)"
                    >
                      <Paperclip className="w-4 h-4" />
                    </button>

                    {/* Text Input */}
                    <input
                      type="text"
                      value={dockInputText}
                      onChange={(e) => setDockInputText(e.target.value)}
                      onKeyDown={(e) => e.key === "Enter" && handleDockSubmit()}
                      placeholder="Ask SAM or instruct a task... (Press Enter)"
                      disabled={status !== "CONNECTED"}
                      className="flex-1 bg-transparent text-xs font-mono text-sam-text-primary placeholder:text-sam-text-muted outline-none disabled:opacity-50"
                    />

                    {/* Send Button */}
                    <button
                      onClick={handleDockSubmit}
                      disabled={(!dockInputText.trim() && dockAttachments.length === 0) || status !== "CONNECTED"}
                      className="p-1.5 rounded-lg bg-muted-blue-600 hover:bg-muted-blue-500 text-white disabled:bg-graphite-800 disabled:text-sam-text-muted disabled:cursor-not-allowed transition-colors"
                      title="Send instruction"
                    >
                      <Send className="w-3.5 h-3.5" />
                    </button>

                    {/* Dedicated Microphone Control Button */}
                    <button
                      onClick={handleToggleMic}
                      disabled={status !== "CONNECTED" || isMicToggling}
                      className={`p-1.5 rounded-lg border transition-all ${
                        micLifecycle === "REQUESTING_PERMISSION" || isMicToggling
                          ? "bg-muted-blue-600/20 border-muted-blue-500/50 text-muted-blue-300 animate-pulse"
                          : micLifecycle === "PERMISSION_REQUIRED"
                          ? "bg-amber-500/10 border-amber-500/40 text-amber-300 hover:bg-amber-500/20"
                          : isMicListening
                          ? "bg-muted-blue-600/20 border-muted-blue-500/50 text-muted-blue-300 hover:bg-muted-blue-600/30"
                          : "bg-graphite-850 border-graphite-700 text-sam-text-muted hover:bg-graphite-800 hover:text-sam-text-secondary"
                      } disabled:opacity-30 disabled:cursor-not-allowed`}
                      title={
                        micLifecycle === "PERMISSION_REQUIRED"
                          ? "Grant Microphone Permission (click to allow access)"
                          : micLifecycle === "REQUESTING_PERMISSION"
                          ? "Requesting Microphone Permission..."
                          : isMicListening
                          ? "Mute Microphone (listening active)"
                          : "Unmute Microphone (listening disabled)"
                      }
                    >
                      {micLifecycle === "REQUESTING_PERMISSION" || isMicToggling ? (
                        <Loader2 className="w-3.5 h-3.5 text-muted-blue-400 animate-spin" />
                      ) : micLifecycle === "PERMISSION_REQUIRED" ? (
                        <MicOff className="w-3.5 h-3.5 text-amber-400" />
                      ) : isMicListening ? (
                        <Mic className="w-3.5 h-3.5 text-muted-blue-400" />
                      ) : (
                        <MicOff className="w-3.5 h-3.5 text-sam-text-muted" />
                      )}
                    </button>
                  </div>

                  {/* Quick Action Buttons */}
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => {
                        setIsChatOpen((prev) => !prev);
                        setDrawerTab("CHAT");
                      }}
                      className={`px-3 py-2 rounded-xl border text-xs font-mono font-medium flex items-center gap-1.5 shadow-lg transition-colors ${
                        isChatOpen && drawerTab === "CHAT"
                          ? "bg-graphite-800 text-muted-blue-400 border-muted-blue-500/40"
                          : "bg-graphite-900 hover:bg-graphite-850 text-sam-text-secondary hover:text-sam-text-primary border-graphite-700"
                      }`}
                      title="Toggle Conversation Drawer (Ctrl+K)"
                    >
                      <MessageSquare className="w-3.5 h-3.5 text-muted-blue-400" />
                      <span>Chat</span>
                      {conversationCount > 0 && (
                        <span className="px-1.5 py-0.2 rounded-full bg-graphite-800 text-muted-blue-300 text-[10px] font-bold border border-graphite-700">
                          {conversationCount}
                        </span>
                      )}
                    </button>

                    <button
                      onClick={() => {
                        setIsChatOpen(true);
                        setDrawerTab("TIMELINE");
                      }}
                      className={`p-2 rounded-xl border text-xs font-mono font-medium flex items-center gap-1.5 shadow-lg transition-colors ${
                        isChatOpen && drawerTab === "TIMELINE"
                          ? "bg-graphite-800 text-muted-blue-400 border-muted-blue-500/40"
                          : "bg-graphite-900 hover:bg-graphite-850 text-sam-text-secondary hover:text-sam-text-primary border-graphite-700"
                      }`}
                      title="Open Activity Timeline"
                    >
                      <Activity className="w-4 h-4 text-muted-blue-400" />
                    </button>
                  </div>
                </div>
              </div>
            </div>

            {/* Backdrop Scrim when Drawer is Open on Small Screens */}
            {isChatOpen && (
              <div
                className="fixed inset-0 bg-black/40 z-20 sm:hidden transition-opacity"
                onClick={() => setIsChatOpen(false)}
              />
            )}

            {/* COLLAPSIBLE CONVERSATION & TIMELINE OVERLAY DRAWER */}
            {isChatOpen && (
              <div className="absolute top-0 right-0 w-full sm:w-[440px] md:w-[480px] h-full bg-graphite-900/95 backdrop-blur-md border-l border-graphite-700 flex flex-col z-30 shadow-2xl transition-transform duration-300">
                {/* Drawer Header */}
                <div className="p-3 border-b border-graphite-750 flex items-center justify-between bg-graphite-900 select-none">
                  <div className="flex items-center gap-1 bg-graphite-950 p-0.5 rounded-lg border border-graphite-800">
                    <button
                      onClick={() => setDrawerTab("CHAT")}
                      className={`px-3 py-1 rounded text-xs font-mono font-medium transition-colors ${
                        drawerTab === "CHAT"
                          ? "bg-graphite-800 text-muted-blue-400 border border-graphite-700 shadow-sm"
                          : "text-sam-text-muted hover:text-sam-text-primary"
                      }`}
                    >
                      Conversation
                    </button>
                    <button
                      onClick={() => setDrawerTab("TIMELINE")}
                      className={`px-3 py-1 rounded text-xs font-mono font-medium transition-colors ${
                        drawerTab === "TIMELINE"
                          ? "bg-graphite-800 text-muted-blue-400 border border-graphite-700 shadow-sm"
                          : "text-sam-text-muted hover:text-sam-text-primary"
                      }`}
                    >
                      Activity Timeline
                    </button>
                  </div>

                  <div className="flex items-center gap-2">
                    <span className="text-[10px] font-mono text-sam-text-muted hidden sm:inline">
                      Esc to close
                    </span>
                    <button
                      onClick={() => setIsChatOpen(false)}
                      className="p-1 rounded bg-graphite-850 hover:bg-graphite-800 text-sam-text-muted hover:text-sam-text-primary border border-graphite-750 transition-colors"
                      title="Close drawer (Esc)"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </div>
                </div>

                {/* Drawer Body */}
                <div className="flex-1 flex flex-col overflow-hidden bg-graphite-950">
                  {drawerTab === "CHAT" ? (
                    <>
                      <MessageList events={events} />
                      <PromptInput
                        onSend={handleSendPrompt}
                        disabled={status !== "CONNECTED"}
                        isMicListening={isMicListening}
                        onToggleMic={handleToggleMic}
                        isMicToggling={isMicToggling}
                        micState={micLifecycle}
                        micError={micError}
                      />
                    </>
                  ) : (
                    <ActivityTimeline
                      events={events}
                      onSelectTask={(id) => setSelectedTaskId(id)}
                    />
                  )}
                </div>
              </div>
            )}
          </div>
        )}

        {activeTab === "SYSTEM" && <SystemDiagnostics />}

        {activeTab === "TASKS" && (
          <div className="p-6 overflow-y-auto flex-1 max-w-4xl mx-auto space-y-6 select-none">
            <div>
              <h2 className="text-sm font-semibold text-sam-text-primary uppercase tracking-wider font-mono">
                Task Management & Lifecycle
              </h2>
              <p className="text-xs text-sam-text-muted mt-0.5">
                Inspect, monitor, and cancel tasks managed by SAM's deterministic scheduler.
              </p>
            </div>

            {/* Pending Approvals Banner if any */}
            {pendingApprovals.length > 0 && (
              <div className="p-3.5 bg-status-warning-bg border border-status-warning-border rounded-lg space-y-2">
                <span className="text-[10px] font-mono font-bold uppercase tracking-wider text-amber-400 block">
                  ⚠ Action Required ({pendingApprovals.length} Pending Approval)
                </span>
                {pendingApprovals.map((appr) => (
                  <ApprovalCard
                    key={appr.approval_id}
                    approval={appr}
                    onResolve={handleResolveApproval}
                    isResolving={isResolving}
                  />
                ))}
              </div>
            )}

            {/* Authoritative Task List */}
            <TaskList
              onSelectTask={(task) => setSelectedTaskId(task.task_id)}
              refreshTrigger={taskRefreshTrigger}
            />
          </div>
        )}

        {activeTab === "AGENTS" && <AgentsView />}

        {activeTab === "FILES" && <FilesView />}

        {activeTab === "SETTINGS" && <SettingsView />}
      </main>

      {/* Task Detail Modal */}
      {selectedTaskId && (
        <TaskDetailModal
          taskId={selectedTaskId}
          onClose={() => setSelectedTaskId(null)}
          onTaskUpdated={() => setTaskRefreshTrigger((prev) => prev + 1)}
        />
      )}
    </div>
  );
};
