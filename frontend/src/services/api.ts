import { PendingApproval } from "../types/approvals";
import { CanonicalTaskItem, TaskDetail, TaskEventItem } from "../types/tasks";
import { isTauri, getNativeSessionToken, getNativeBackendPort } from "./tauriBridge";
import { webSocketService } from "./websocketService";

let BASE_URL = import.meta.env.VITE_BACKEND_URL || "http://127.0.0.1:8765";
let sessionToken: string | null = null;
let initPromise: Promise<void> | null = null;
let authInvalidated: boolean = false;

export function isAuthInvalidated(): boolean {
  return authInvalidated;
}

export function clearInvalidSession(): void {
  authInvalidated = true;
  sessionToken = null;
  try { window.sessionStorage.removeItem("sam_dash_token"); } catch {}
  webSocketService.setSessionToken(null);
  webSocketService.disconnect();
}

export async function ensureApiReady(): Promise<void> {
  if (sessionToken && BASE_URL) return;
  if (!initPromise) {
    initPromise = (async () => {
      if (isTauri()) {
        try {
          const [token, port] = await Promise.all([
            getNativeSessionToken(),
            getNativeBackendPort(),
          ]);
          if (port) {
            BASE_URL = `http://127.0.0.1:${port}`;
            webSocketService.setUrl(`ws://127.0.0.1:${port}/ws`);
          }
          if (token) {
            sessionToken = token;
            webSocketService.setSessionToken(token);
          }
        } catch (err) {
          console.warn("[API] Failed to initialize Tauri auth context:", err);
        }
        return;
      }
      // Browser-hosted dashboard (Phase V3-C.1): exchange single-use #bootstrap=<code> fragment
      try {
        const hash = typeof window !== "undefined" ? window.location.hash || "" : "";
        const m = hash.match(/bootstrap=([A-Za-z0-9_-]{8,128})/);
        if (m) {
          const code = m[1];
          // Immediately clear fragment so it never lingers in browser history
          window.history.replaceState(null, "", window.location.pathname + window.location.search);
          const ex = await fetch(`${BASE_URL}/api/auth/bootstrap-exchange`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code }),
          });
          if (ex.ok) {
            const data = await ex.json();
            if (data?.token) {
              sessionToken = String(data.token);
              try { window.sessionStorage.setItem("sam_dash_token", sessionToken); } catch {}
              webSocketService.setSessionToken(sessionToken);
              return;
            }
          }
        }
        // Refresh resilience within same browser tab ONLY (never localStorage)
        const cached = typeof window !== "undefined" ? window.sessionStorage.getItem("sam_dash_token") : null;
        if (cached) {
          sessionToken = cached;
          webSocketService.setSessionToken(cached);
        }
      } catch (err) {
        console.warn("[API] Browser bootstrap exchange failed:", err);
      }
    })();
  }
  await initPromise;
}

export function setApiBaseUrl(url: string) {
  BASE_URL = url;
  const wsUrl = url.replace(/^http/, "ws") + "/ws";
  webSocketService.setUrl(wsUrl);
}

export function getApiBaseUrl(): string {
  return BASE_URL;
}

export function setApiSessionToken(token: string | null) {
  sessionToken = token;
  if (token) {
    webSocketService.setSessionToken(token);
  }
}

export function getApiSessionToken(): string | null {
  return sessionToken;
}

function getHeaders(extraHeaders?: HeadersInit): HeadersInit {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (sessionToken) {
    headers["X-Session-Token"] = sessionToken;
  }
  if (extraHeaders) {
    Object.assign(headers, extraHeaders);
  }
  return headers;
}

/**
 * Robust wrapper around fetch that guarantees auth initialization,
 * attaches session token, and seamlessly handles token recovery on 401.
 */
async function authenticatedFetch(input: string, init?: RequestInit): Promise<Response> {
  await ensureApiReady();
  // Fail-closed: stop repeated unauthorized REST polling storm on invalid browser session.
  if (!isTauri() && (authInvalidated || !sessionToken)) {
    throw new Error("Unauthorized: dashboard session expired or missing; reopen Dashboard from SAM tray.");
  }

  const headers = getHeaders(init?.headers);

  let res: Response;
  try {
    res = await fetch(input, { ...init, headers });
  } catch (networkErr: any) {
    // If loopback fetch failed, retry once if Tauri environment might have assigned a dynamic port
    if (isTauri()) {
      const port = await getNativeBackendPort();
      if (port && !input.includes(`:${port}`)) {
        BASE_URL = `http://127.0.0.1:${port}`;
        const updatedInput = input.replace(/http:\/\/127\.0\.0\.1:\d+/, BASE_URL);
        return fetch(updatedInput, { ...init, headers });
      }
    }
    throw networkErr;
  }

  // Handle ephemeral token mismatch in Tauri desktop runtime
  if (res.status === 401) {
    if (isTauri()) {
      const token = await getNativeSessionToken();
      if (token && token !== sessionToken) {
        setApiSessionToken(token);
        const retryHeaders = getHeaders(init?.headers);
        return fetch(input, { ...init, headers: retryHeaders });
      }
    } else {
      // Browser dashboard: immediately stop polling storm until reopened with fresh #bootstrap=<code>
      clearInvalidSession();
    }
  }

  return res;
}

export async function fetchHealth() {
  const res = await authenticatedFetch(`${BASE_URL}/health`);
  if (!res.ok) throw new Error(`Health check failed: ${res.statusText}`);
  return res.json();
}



export async function submitCommand(text: string, metadata?: Record<string, any>) {
  const res = await authenticatedFetch(`${BASE_URL}/api/commands`, {
    method: "POST",
    body: JSON.stringify({
      text,
      source: "REACT_DESKTOP",
      metadata: metadata || {},
    }),
  });
  if (!res.ok) throw new Error(`Failed to submit command: ${res.statusText}`);
  return res.json();
}



export async function fetchPendingApprovals(): Promise<PendingApproval[]> {
  const res = await authenticatedFetch(`${BASE_URL}/api/approvals/pending`);
  if (!res.ok) throw new Error(`Failed to fetch pending approvals: ${res.statusText}`);
  return res.json();
}



export async function resolveApproval(
  decision: "APPROVED" | "REJECTED",
  approvalId?: string,
  confirmationId?: string,
  approvedArguments?: Record<string, any>
) {
  const res = await authenticatedFetch(`${BASE_URL}/api/approvals/resolve`, {
    method: "POST",
    body: JSON.stringify({
      decision,
      approval_id: approvalId,
      confirmation_id: confirmationId,
      user_id: "desktop_user",
      approved_arguments: approvedArguments,
    }),
  });
  if (!res.ok) throw new Error(`Failed to resolve approval: ${res.statusText}`);
  return res.json();
}



export async function fetchTelemetry() {
  const res = await authenticatedFetch(`${BASE_URL}/api/system/telemetry`);
  if (!res.ok) throw new Error(`Failed to fetch telemetry: ${res.statusText}`);
  return res.json();
}



export interface FileDiffResult {
  file_path: string;
  exists: boolean;
  diff: string;
  original_size_bytes: number;
  proposed_size_bytes: number;
}

export async function fetchFileDiff(filePath: string, proposedContent: string): Promise<FileDiffResult> {
  const res = await authenticatedFetch(`${BASE_URL}/api/files/diff`, {
    method: "POST",
    body: JSON.stringify({
      file_path: filePath,
      proposed_content: proposedContent,
    }),
  });
  if (!res.ok) throw new Error(`Failed to fetch file diff: ${res.statusText}`);
  return res.json();
}



export interface FileScopeRequest {
  paths: string[];
  scopes?: string[];
  session_id?: string;
  recursive?: boolean;
  ttl_seconds?: number;
}

export interface FileScopeResponse {
  success: boolean;
  granted: Array<{
    path: string;
    scopes: string[];
    is_directory: boolean;
    expires_at_utc?: string;
  }>;
  rejected: Array<{
    path: string;
    reason: string;
  }>;
  message: string;
}

export interface FileMetadata {
  path: string;
  exists: boolean;
  is_directory: boolean;
  size_bytes: number;
  sha256?: string;
  modified_at_utc?: string;
  readable: boolean;
  writable: boolean;
  mime_type?: string;
}

export interface FileReadResult {
  file_path: string;
  content: string;
  size_bytes: number;
  truncated: boolean;
  sha256: string;
  encoding: string;
}

export async function scopeFiles(req: FileScopeRequest): Promise<FileScopeResponse> {
  const res = await authenticatedFetch(`${BASE_URL}/api/files/scope`, {
    method: "POST",
    body: JSON.stringify({
      paths: req.paths,
      scopes: req.scopes || ["READ"],
      session_id: req.session_id || "desktop_session",
      recursive: req.recursive || false,
      ttl_seconds: req.ttl_seconds ?? 3600.0,
    }),
  });
  if (!res.ok) throw new Error(`Failed to scope files: ${res.statusText}`);
  return res.json();
}



export async function getFileMetadata(path: string, sessionId?: string): Promise<FileMetadata> {
  const url = new URL(`${BASE_URL}/api/files/metadata`);
  url.searchParams.set("path", path);
  if (sessionId) url.searchParams.set("session_id", sessionId);

  const res = await authenticatedFetch(url.toString());
  if (!res.ok) throw new Error(`Failed to get file metadata: ${res.statusText}`);
  return res.json();
}



export async function readFileContent(
  filePath: string,
  maxBytes?: number,
  sessionId?: string
): Promise<FileReadResult> {
  const res = await authenticatedFetch(`${BASE_URL}/api/files/read`, {
    method: "POST",
    body: JSON.stringify({
      file_path: filePath,
      max_bytes: maxBytes || 10 * 1024 * 1024,
      session_id: sessionId || "desktop_session",
    }),
  });
  if (!res.ok) throw new Error(`Failed to read file content: ${res.statusText}`);
  return res.json();
}



export async function fetchTasks(
  status?: string,
  sessionId?: string,
  limit: number = 50
): Promise<{ tasks: CanonicalTaskItem[]; total: number }> {
  const url = new URL(`${BASE_URL}/api/tasks`);
  if (status) url.searchParams.set("status", status);
  if (sessionId) url.searchParams.set("session_id", sessionId);
  url.searchParams.set("limit", limit.toString());

  const res = await authenticatedFetch(url.toString());
  if (!res.ok) throw new Error(`Failed to fetch tasks: ${res.statusText}`);
  return res.json();
}



export async function fetchTaskDetail(taskId: string): Promise<TaskDetail> {
  const res = await authenticatedFetch(`${BASE_URL}/api/tasks/${encodeURIComponent(taskId)}`);
  if (!res.ok) throw new Error(`Failed to fetch task details: ${res.statusText}`);
  return res.json();
}



export async function fetchTaskEvents(
  taskId: string,
  limit: number = 100
): Promise<{ task_id: string; events: TaskEventItem[] }> {
  const url = new URL(`${BASE_URL}/api/tasks/${encodeURIComponent(taskId)}/events`);
  url.searchParams.set("limit", limit.toString());

  const res = await authenticatedFetch(url.toString());
  if (!res.ok) throw new Error(`Failed to fetch task events: ${res.statusText}`);
  return res.json();
}



export async function cancelTask(
  taskId: string,
  reason?: string
): Promise<{ task_id: string; success: boolean; message: string; status: string }> {
  const res = await authenticatedFetch(`${BASE_URL}/api/tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: "POST",
    body: JSON.stringify({
      task_id: taskId,
      reason: reason || "Cancelled by user via desktop UI",
    }),
  });
  if (!res.ok) throw new Error(`Failed to cancel task: ${res.statusText}`);
  return res.json();
}


export async function modifyTask(
  taskId: string,
  payload: {
    updated_goal?: string;
    updated_parameters?: Record<string, any>;
    updated_constraints?: string[];
    reason?: string;
    session_id?: string;
  }
): Promise<{
  task_id: string;
  modification_request_id: string;
  accepted: boolean;
  status: string;
  active_plan_id?: string | null;
  active_plan_version?: number | null;
  waiting_for_settlement?: boolean;
  clarification_question?: string | null;
  blocked_by_uncertainty?: boolean;
  preserved_step_ids?: string[];
  superseded_step_ids?: string[];
  invalidated_approval_ids?: string[];
  message: string;
}> {
  const res = await authenticatedFetch(`${BASE_URL}/api/tasks/${encodeURIComponent(taskId)}/modify`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to modify task: ${res.statusText}`);
  return res.json();
}



export interface AgentPoolWorker {
  agent_id: string;
  task_id: string | null;
  state: string;
  current_operation: string;
  resources: string[];
  llm_usage: boolean;
  started_at: number | null;
  queue_position: number | null;
}

export interface SystemRole {
  role: string;
  status: string;
  description: string;
}

export interface AgentsPanelState {
  system_roles: SystemRole[];
  actual_agent_pool: AgentPoolWorker[];
  max_active_agents: number;
  active_tasks_count: number;
  queued_tasks: Array<{
    task_id: string;
    command: string;
    status: string;
    priority: string;
    required_resources: string[];
  }>;
}

export async function fetchAgents(): Promise<AgentsPanelState> {
  const res = await authenticatedFetch(`${BASE_URL}/api/agents`);
  if (!res.ok) throw new Error(`Failed to fetch agents telemetry: ${res.statusText}`);
  return res.json();
}



export interface FilePermissionsData {
  project_root: string;
  path_sanitizer_enabled: boolean;
  protected_paths: string[];
  active_grants: Array<{
    path: string;
    scopes: string[];
    is_directory: boolean;
    recursive: boolean;
    session_id: string;
    task_id: string | null;
    granted_at: number;
  }>;
  recent_audit_records: Array<{
    entry_id: string;
    event_type: string;
    target_resource: string;
    decision: string;
    user_id: string;
    timestamp: number;
  }>;
}

export async function fetchFilePermissions(): Promise<FilePermissionsData> {
  const res = await authenticatedFetch(`${BASE_URL}/api/files/permissions`);
  if (!res.ok) throw new Error(`Failed to fetch file permissions: ${res.statusText}`);
  return res.json();
}



export interface RuntimeSettingsData {
  status: string;
  settings: Record<string, any>;
}

export async function fetchSettings(): Promise<RuntimeSettingsData> {
  const res = await authenticatedFetch(`${BASE_URL}/api/settings`);
  if (!res.ok) throw new Error(`Failed to fetch settings: ${res.statusText}`);
  return res.json();
}



export async function updateSettings(
  updates: Record<string, any>
): Promise<{ status: string; message: string; settings: Record<string, any> }> {
  const res = await authenticatedFetch(`${BASE_URL}/api/settings`, {
    method: "POST",
    body: JSON.stringify(updates),
  });
  if (!res.ok) {
    const errData = await res.json().catch(() => ({}));
    throw new Error(errData?.detail?.message || `Failed to update settings: ${res.statusText}`);
  }
  return res.json();
}

export interface MicrophoneStatusData {
  status: "ON" | "MUTED" | "OFF";
  listening: boolean;
  streaming: boolean;
  device_name?: string;
}

export async function fetchMicrophoneStatus(): Promise<MicrophoneStatusData> {
  const res = await authenticatedFetch(`${BASE_URL}/api/audio/microphone`);
  if (!res.ok) throw new Error(`Failed to fetch microphone status: ${res.statusText}`);
  return res.json();
}

export async function setMicrophoneListening(
  actionOrEnabled: boolean | "toggle" | "enable" | "disable"
): Promise<MicrophoneStatusData> {
  const payload =
    typeof actionOrEnabled === "boolean"
      ? { listening: actionOrEnabled }
      : { action: actionOrEnabled };
  const res = await authenticatedFetch(`${BASE_URL}/api/audio/microphone`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to set microphone state: ${res.statusText}`);
  return res.json();
}

export async function fetchPendingBrowserInteractions(): Promise<{
  interactions: any[];
  profiles: any[];
  preferred_profile_id: string | null;
}> {
  const res = await authenticatedFetch(`${BASE_URL}/api/browser/interactions/pending`);
  if (!res.ok) throw new Error(`Failed to fetch pending browser interactions: ${res.statusText}`);
  return res.json();
}

export async function resolveBrowserInteraction(payload: {
  interaction_id: string;
  task_id: string;
  profile_id?: string;
  remember_preference?: boolean;
  user_response: string;
}): Promise<any> {
  const res = await authenticatedFetch(`${BASE_URL}/api/browser/interactions/resolve`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to resolve browser interaction: ${res.statusText}`);
  return res.json();
}

export interface ExecutionVisualizationPreferences {
  show_virtual_cursor: boolean;
  highlight_active_elements: boolean;
  show_action_descriptions: boolean;
  performance_mode: boolean;
}

export interface BrowserPreferencesData {
  profiles: Array<{
    profile_id: string;
    display_name: string;
    user_data_dir: string;
    kind: string;
    is_default: boolean;
    last_used_at: number;
  }>;
  preferred_profile_id: string | null;
  browser_visibility: "visible" | "background";
  execution_visualization?: ExecutionVisualizationPreferences;
}

export async function fetchBrowserPreferences(): Promise<BrowserPreferencesData> {
  const res = await authenticatedFetch(`${BASE_URL}/api/browser/preferences`);
  if (!res.ok) throw new Error(`Failed to fetch browser preferences: ${res.statusText}`);
  return res.json();
}

export async function updateBrowserPreferences(payload: {
  preferred_profile_id?: string | null;
  browser_visibility?: "visible" | "background";
  create_profile_id?: string;
  create_display_name?: string;
  execution_visualization?: Partial<ExecutionVisualizationPreferences>;
}): Promise<BrowserPreferencesData> {
  const res = await authenticatedFetch(`${BASE_URL}/api/browser/preferences`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to update browser preferences: ${res.statusText}`);
  return res.json();
}

export async function focusBrowserWindow(payload?: {
  instance_id?: string;
  title_hint?: string;
}): Promise<{ verified: boolean; status: string; target_hwnd?: number; reason?: string }> {
  const res = await authenticatedFetch(`${BASE_URL}/api/browser/focus`, {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
  if (!res.ok) throw new Error(`Failed to focus browser window: ${res.statusText}`);
  return res.json();
}

export interface SafetyStatusPayload {
  status: {
    state: string;
    is_emergency_stopped?: boolean;
    safety_generation?: number;
    hook_health?: { status?: string; last_error?: string };
    active_lease_count?: number;
    in_flight_actions?: number;
  };
  counters: Record<string, number>;
  recent_latencies: Array<Record<string, any>>;
  arbiter: Record<string, any>;
}

export async function fetchSafetyStatus(): Promise<SafetyStatusPayload> {
  const res = await authenticatedFetch(`${BASE_URL}/api/safety/status`);
  if (!res.ok) throw new Error(`Failed to fetch safety status: ${res.statusText}`);
  return res.json();
}

export async function triggerEmergencyStop(reason?: string): Promise<{
  success: boolean;
  state: string;
  safety_generation: number;
  reason: string;
  detail: string;
}> {
  const res = await authenticatedFetch(`${BASE_URL}/api/safety/emergency-stop`, {
    method: "POST",
    body: JSON.stringify({
      source: "trusted_ui",
      reason: reason || "Emergency stop clicked in SAM Desktop UI",
      authorized_by: "desktop_user",
    }),
  });
  if (!res.ok) throw new Error(`Failed to trigger emergency stop: ${res.statusText}`);
  return res.json();
}

export async function resetSafetyLatch(reason?: string): Promise<{
  success: boolean;
  state: string;
  safety_generation: number;
  reason: string;
  detail: string;
}> {
  const res = await authenticatedFetch(`${BASE_URL}/api/safety/reset`, {
    method: "POST",
    body: JSON.stringify({
      source: "trusted_ui",
      reason: reason || "Operator reset from SAM Desktop UI",
      authorized_by: "desktop_user",
    }),
  });
  if (!res.ok) throw new Error(`Failed to reset safety latch: ${res.statusText}`);
  return res.json();
}



