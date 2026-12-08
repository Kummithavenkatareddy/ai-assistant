/**
 * Human-readable message and content normalization helpers.
 * Prevents raw internal Python dictionaries/JSON strings from appearing in the user conversation.
 */

export function formatConversationContent(rawContent: string, type?: string): string {
  if (!rawContent || typeof rawContent !== "string") {
    return "";
  }

  const trimmed = rawContent.trim();

  // Handle specific known error codes
  if (trimmed.includes("NoUsableCDPSession")) {
    return "Browser search failed: Chrome CDP session is not available. Please verify Chrome is running with remote debugging or start with scripts/start_chrome_cdp.py.";
  }

  // Detect serialized Python dict (e.g. "{'action': ...}") or JSON ("{\"action\": ...}")
  const isDictLike =
    (trimmed.startsWith("{") && trimmed.endsWith("}")) ||
    (trimmed.startsWith("[{") && trimmed.endsWith("}]"));

  if (!isDictLike) {
    return trimmed;
  }

  try {
    // Attempt standard JSON parse after replacing single quotes with double quotes
    const normalizedJson = trimmed
      .replace(/'/g, '"')
      .replace(/True/g, "true")
      .replace(/False/g, "false")
      .replace(/None/g, "null");

    const parsed = JSON.parse(normalizedJson);
    const item = Array.isArray(parsed) ? parsed[0] : parsed;

    if (item && typeof item === "object") {
      const action = item.action || item.tool_name || item.operation || "";
      const query = item.query || item.search_term || item.q || "";
      const site = item.site || item.engine || item.platform || "Google";
      const target = item.target || item.app || item.app_name || "";
      const contact = item.contact || item.recipient || "";
      const url = item.url || item.link || "";

      if (type === "TASK_FAILED") {
        if (action === "browser_search") {
          return `Browser search for "${query || 'query'}" failed on ${site}.`;
        }
        if (action === "open_app") {
          return `Failed to open ${target || 'application'}.`;
        }
        if (action === "whatsapp_send") {
          return `Failed to send WhatsApp message to ${contact || 'contact'}.`;
        }
        return `Task failed during execution of ${action || 'operation'}.`;
      }

      if (action === "browser_search") {
        return `Searching ${site} for "${query}"...`;
      }
      if (action === "browser_open" || action === "open_url") {
        return `Navigating to ${url || target || 'website'}...`;
      }
      if (action === "open_app" || action === "launch_app") {
        return `Opening ${target || 'application'}...`;
      }
      if (action === "close_app") {
        return `Closing ${target || 'application'}...`;
      }
      if (action === "whatsapp_send" || action === "whatsapp_send_message") {
        return `Sending WhatsApp message to ${contact}...`;
      }
      if (action === "spotify_play" || action === "spotify_search") {
        return `Playing "${query || 'music'}" on Spotify...`;
      }
      if (action === "media_control") {
        return `Adjusting media playback (${item.command || 'control'})...`;
      }

      // If summary or message field exists inside the dict
      if (item.summary && typeof item.summary === "string") {
        return item.summary;
      }
      if (item.message && typeof item.message === "string") {
        return item.message;
      }
    }
  } catch {
    // Regex fallback for Python dict patterns if JSON parse fails
    const actionMatch = trimmed.match(/['"]action['"]\s*:\s*['"]([^'"]+)['"]/);
    const queryMatch = trimmed.match(/['"]query['"]\s*:\s*['"]([^'"]+)['"]/);
    const siteMatch = trimmed.match(/['"]site['"]\s*:\s*['"]([^'"]+)['"]/) || trimmed.match(/['"]engine['"]\s*:\s*['"]([^'"]+)['"]/);
    const targetMatch = trimmed.match(/['"]target['"]\s*:\s*['"]([^'"]+)['"]/);

    if (actionMatch) {
      const act = actionMatch[1];
      const q = queryMatch ? queryMatch[1] : "";
      const s = siteMatch ? siteMatch[1] : "Google";
      const tgt = targetMatch ? targetMatch[1] : "";

      if (act === "browser_search") {
        return `Searching ${s} for "${q}"...`;
      }
      if (act === "open_app") {
        return `Opening ${tgt || 'application'}...`;
      }
      if (act === "browser_open") {
        return `Opening browser to ${tgt || 'URL'}...`;
      }
    }
  }

  return trimmed;
}

export function formatDuration(seconds: number): string {
  if (seconds < 0 || isNaN(seconds)) return "0s";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const mins = Math.floor(seconds / 60);
  const secs = Math.round(seconds % 60);
  if (mins < 60) return `${mins}m ${secs}s`;
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  return `${hours}h ${remMins}m`;
}

