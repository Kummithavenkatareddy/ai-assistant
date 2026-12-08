/**
 * Scoped Tauri 2 Native Integration Bridge.
 * Detects whether the application is running inside the Tauri native desktop shell
 * and exposes native file picker and notification capabilities with graceful fallbacks.
 */

export function isTauri(): boolean {
  return typeof window !== "undefined" && Boolean((window as any).__TAURI_INTERNALS__);
}

/**
 * Retrieves the cryptographic session token from Tauri host environment.
 */
export async function getNativeSessionToken(): Promise<string | null> {
  if (isTauri()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      const token = await invoke<string>("get_session_token");
      return token;
    } catch (err) {
      console.warn("[TauriBridge] Failed to retrieve native session token:", err);
    }
  }
  return null;
}

/**
 * Retrieves the dynamic backend port from Tauri host environment.
 */
export async function getNativeBackendPort(): Promise<number | null> {
  if (isTauri()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      const port = await invoke<number>("get_backend_port");
      return port;
    } catch (err) {
      console.warn("[TauriBridge] Failed to retrieve native backend port:", err);
    }
  }
  return null;
}

export interface SelectedFile {
  path: string;
  name: string;
}

/**
 * Opens a native desktop file selection dialog.
 */
export async function openNativeFileDialog(multiple: boolean = false): Promise<SelectedFile[]> {
  if (isTauri()) {
    try {
      const { open } = await import("@tauri-apps/plugin-dialog");
      const selected = await open({
        multiple,
        directory: false,
        title: "Select File Attachment",
      });

      if (!selected) return [];
      const paths = Array.isArray(selected) ? selected : [selected];
      return paths.map((p) => ({
        path: p,
        name: p.split(/[\\/]/).pop() || p,
      }));
    } catch (err) {
      console.warn("[TauriBridge] Native file dialog failed, falling back to input:", err);
    }
  }

  // Browser fallback for development
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = multiple;
    input.onchange = (e: any) => {
      const files = Array.from(e.target.files as FileList).map((f) => ({
        path: f.name,
        name: f.name,
      }));
      resolve(files);
    };
    input.click();
  });
}

/**
 * Displays a desktop system notification.
 */
export async function sendNativeNotification(title: string, body: string): Promise<void> {
  if (isTauri()) {
    try {
      const { sendNotification, isPermissionGranted, requestPermission } = await import(
        "@tauri-apps/plugin-notification"
      );
      let permitted = await isPermissionGranted();
      if (!permitted) {
        const permission = await requestPermission();
        permitted = permission === "granted";
      }
      if (permitted) {
        sendNotification({ title, body });
      }
    } catch (err) {
      console.warn("[TauriBridge] Failed to send native notification:", err);
    }
  } else if ("Notification" in window && Notification.permission === "granted") {
    new Notification(title, { body });
  }
}

