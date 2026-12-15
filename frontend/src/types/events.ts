export type SystemState =
  | "IDLE"
  | "BOOT"
  | "INITIALIZING"
  | "LISTENING"
  | "THINKING"
  | "EXECUTING"
  | "SPEAKING"
  | "WAITING_FOR_CONFIRMATION"
  | "ERROR";

export type UserEventType =
  | "USER_MESSAGE"
  | "SAM_RESPONSE"
  | "SUBMITTED"
  | "QUEUED"
  | "TASK_QUEUED"
  | "TASK_STARTED"
  | "STARTED"
  | "TASK_PROGRESS"
  | "PLANNING"
  | "PLAN_CREATED"
  | "EXECUTING"
  | "EXECUTION_STARTED"
  | "TOOL_INVOKED"
  | "ACTION_IN_PROGRESS"
  | "WAITING_APPROVAL"
  | "CONFIRMATION_REQUIRED"
  | "APPROVAL_RESOLVED"
  | "VERIFYING"
  | "VERIFICATION_STARTED"
  | "VERIFICATION_COMPLETED"
  | "TASK_COMPLETED"
  | "COMPLETED"
  | "TASK_FAILED"
  | "FAILED"
  | "TASK_CANCELLED"
  | "CANCELLED"
  | "OUTCOME_UNKNOWN"
  | "FILE_OPERATION"
  | (string & {});

export interface UserEventPayload {
  event_id?: string;
  task_id?: string;
  agent_id?: string;
  tool_name?: string;
  attempt_id?: string;
  type: UserEventType;
  content: string;
  timestamp: number;
  time_str: string;
  metadata?: Record<string, any>;
}

export interface WebSocketEventMessage {
  tasks?: import("./tasks").CanonicalTaskItem[];
  task_snapshot?: import("./tasks").CanonicalTaskItem;
  type: string;
  event_id?: string;
  client_message_id?: string;
  task_id?: string;
  agent_id?: string;
  tool_name?: string;
  attempt_id?: string;
  sub_type?: UserEventType;
  content?: string;
  data?: any;
  state?: SystemState;
  source?: string;
  level?: number;
  rms?: number;
  timestamp: number;
  time_str?: string;
  metadata?: Record<string, any>;
  mic_status?: {
    status?: string;
    listening?: boolean;
    streaming?: boolean;
    device_name?: string;
    track_meta?: Record<string, any>;
    signal?: Record<string, any>;
  };
  voice_state?: string;
  system_state?: SystemState;
  is_speech?: boolean;
  previous_state?: string;
  voice_readiness?: {
    execution_ready?: boolean;
    voice_state?: string;
    voice_session_active?: boolean;
    mic_permission?: string;
    mic_capturing?: boolean;
    mic_receiving_speech_energy?: boolean;
    microphone_signal_level?: number;
    wakeword_ready?: boolean;
    wakeword_model_loaded?: boolean;
    wakeword_detector_active?: boolean;
    wakeword_frames_processed?: number;
    last_wakeword_inference?: number | null;
    last_wakeword_score?: number;
    stt_ready?: boolean;
    tts_ready?: boolean;
    conversation_model_ready?: boolean;
    laya_ready?: boolean;
  };
  conversation?: any[];
  pending_approvals?: any[];
  browser_interactions?: any[];
  initial_greeting_released?: boolean;
  listening?: boolean;
  device_name?: string;
  status?: string;
  request_id?: string;
  session_id?: string;
  turn_id?: string;
  response_generation?: number;
  runtime_instance_id?: string;
  approval_id?: string;
  confirmation_id?: string;
  interaction_id?: string;
  outcome?: string;
  message?: string;
  error_code?: string;
  sample_rate?: number;
  channels?: number;
  encoding?: string;
  total_samples?: number;
  total_chunks?: number;
}

export type ConnectionStatus =
  | "STARTING"
  | "CONNECTING"
  | "CONNECTED"
  | "RECONNECTING"
  | "OFFLINE"
  | "DISCONNECTED"
  | "AUTH_FAILED"
  | "ERROR";

