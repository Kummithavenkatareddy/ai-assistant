import React, { useState, useRef, KeyboardEvent } from "react";
import { Send, Paperclip, X, AlertTriangle, ShieldCheck, Mic, MicOff, Loader2 } from "lucide-react";
import { openNativeFileDialog, SelectedFile } from "../../services/tauriBridge";
import { scopeFiles, getFileMetadata } from "../../services/api";
import { AudioInputLifecycleState, AudioInputError } from "../../services/audio/AudioInputManager";

interface PromptAttachment extends SelectedFile {
  sizeBytes?: number;
  scoped?: boolean;
  rejectedReason?: string;
}

interface PromptInputProps {
  onSend: (text: string, attachments: string[]) => void;
  disabled?: boolean;
  isMicListening?: boolean;
  onToggleMic?: () => void;
  isMicToggling?: boolean;
  micState?: AudioInputLifecycleState;
  micError?: AudioInputError;
}

function formatBytes(bytes?: number): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024) return `(${bytes} B)`;
  if (bytes < 1024 * 1024) return `(${(bytes / 1024).toFixed(1)} KB)`;
  return `(${(bytes / (1024 * 1024)).toFixed(1)} MB)`;
}

export const PromptInput: React.FC<PromptInputProps> = ({
  onSend,
  disabled,
  isMicListening = true,
  onToggleMic,
  isMicToggling = false,
  micState,
  micError,
}) => {
  const [text, setText] = useState("");
  const [attachments, setAttachments] = useState<PromptAttachment[]>([]);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleSend = () => {
    const clean = text.trim();
    const validAttachments = attachments.filter((a) => !a.rejectedReason);
    if (!clean && validAttachments.length === 0) return;

    onSend(
      clean,
      validAttachments.map((a) => a.path)
    );
    setText("");
    setAttachments([]);

    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
  };

  const handleAttach = async () => {
    try {
      const selected = await openNativeFileDialog(true);
      if (selected.length === 0) return;

      try {
        const scopeRes = await scopeFiles({
          paths: selected.map((s) => s.path),
          scopes: ["READ"],
        });

        const rejectedMap = new Map(scopeRes.rejected.map((r) => [r.path, r.reason]));

        const enriched: PromptAttachment[] = await Promise.all(
          selected.map(async (file) => {
            const rejectedReason = rejectedMap.get(file.path);
            if (rejectedReason) {
              return {
                ...file,
                rejectedReason,
                scoped: false,
              };
            }
            let sizeBytes: number | undefined;
            try {
              const meta = await getFileMetadata(file.path);
              sizeBytes = meta.size_bytes;
            } catch {
              // Graceful fallback if metadata call fails
            }
            return {
              ...file,
              scoped: true,
              sizeBytes,
            };
          })
        );

        setAttachments((prev) => [...prev, ...enriched]);
      } catch {
        setAttachments((prev) => [
          ...prev,
          ...selected.map((s) => ({ ...s, scoped: true })),
        ]);
      }
    } catch (err) {
      console.warn("Attachment error:", err);
    }
  };

  const removeAttachment = (index: number) => {
    setAttachments((prev) => prev.filter((_, i) => i !== index));
  };

  return (
    <div className="p-3 border-t border-graphite-700 bg-graphite-900 select-none">
      {/* File Attachments Pills */}
      {attachments.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mb-2 p-1.5 bg-graphite-950 rounded border border-graphite-700">
          {attachments.map((att, idx) => (
            <div
              key={idx}
              className={`flex items-center gap-1.5 text-xs px-2 py-0.5 rounded border ${
                att.rejectedReason
                  ? "bg-status-error-bg text-rose-300 border-status-error-border"
                  : "bg-graphite-850 text-sam-text-primary border-graphite-700"
              }`}
              title={att.rejectedReason ? `Rejected by Security: ${att.rejectedReason}` : att.path}
            >
              {att.rejectedReason ? (
                <AlertTriangle className="w-3 h-3 text-rose-400 shrink-0" />
              ) : (
                <ShieldCheck className="w-3 h-3 text-muted-blue-400 shrink-0" />
              )}
              <span className="font-mono text-[10px] truncate max-w-[160px]">
                {att.name}
              </span>
              {att.sizeBytes !== undefined && (
                <span className="text-[10px] text-sam-text-muted font-mono">
                  {formatBytes(att.sizeBytes)}
                </span>
              )}
              {att.rejectedReason && (
                <span className="text-[9px] text-rose-400 font-semibold uppercase font-mono">
                  Blocked
                </span>
              )}
              <button
                onClick={() => removeAttachment(idx)}
                className="text-sam-text-muted hover:text-rose-400 ml-1"
              >
                <X className="w-2.5 h-2.5" />
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Input Composer */}
      <div className="flex items-end gap-2 bg-graphite-950 border border-graphite-700 rounded-lg p-1.5 focus-within:border-muted-blue-500 transition-colors">
        <button
          type="button"
          onClick={handleAttach}
          disabled={disabled}
          title="Attach files (native picker)"
          className="p-1.5 text-sam-text-muted hover:text-muted-blue-400 hover:bg-graphite-850 rounded transition-colors shrink-0 disabled:opacity-50"
        >
          <Paperclip className="w-4 h-4" />
        </button>

        <textarea
          ref={textareaRef}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            e.target.style.height = "auto";
            e.target.style.height = `${Math.min(e.target.scrollHeight, 120)}px`;
          }}
          onKeyDown={handleKeyDown}
          placeholder="Type a request, press Enter to send, Shift+Enter for new line..."
          disabled={disabled}
          rows={1}
          className="flex-1 bg-transparent text-sam-text-primary placeholder-sam-text-muted text-xs resize-none focus:outline-none max-h-28 py-1 leading-relaxed"
        />

        <button
          type="button"
          onClick={handleSend}
          disabled={disabled || (!text.trim() && attachments.filter((a) => !a.rejectedReason).length === 0)}
          className="p-1.5 bg-muted-blue-600 text-white rounded hover:bg-muted-blue-500 disabled:opacity-40 disabled:hover:bg-muted-blue-600 transition-colors shrink-0"
        >
          <Send className="w-3.5 h-3.5" />
        </button>

        {onToggleMic && (
          <button
            type="button"
            onClick={onToggleMic}
            disabled={disabled || isMicToggling}
            className={`p-1.5 rounded border transition-colors shrink-0 ${
              micState === "REQUESTING_PERMISSION"
                ? "bg-muted-blue-600/20 border-muted-blue-500/50 text-muted-blue-300 animate-pulse"
                : micState === "PERMISSION_REQUIRED"
                ? "bg-amber-500/10 border-amber-500/40 text-amber-300 hover:bg-amber-500/20"
                : isMicListening
                ? "bg-muted-blue-600/20 border-muted-blue-500/50 text-muted-blue-300 hover:bg-muted-blue-600/30"
                : "bg-graphite-850 border-graphite-700 text-sam-text-muted hover:bg-graphite-800 hover:text-sam-text-secondary"
            } disabled:opacity-30 disabled:cursor-not-allowed`}
            title={
              micError
                ? `Microphone Error: ${micError}`
                : micState === "PERMISSION_REQUIRED"
                ? "Grant Microphone Permission"
                : micState === "REQUESTING_PERMISSION"
                ? "Requesting Microphone Permission..."
                : isMicListening
                ? "Mute Microphone"
                : "Unmute Microphone"
            }
          >
            {micState === "REQUESTING_PERMISSION" ? (
              <Loader2 className="w-3.5 h-3.5 text-muted-blue-400 animate-spin" />
            ) : micState === "PERMISSION_REQUIRED" ? (
              <MicOff className="w-3.5 h-3.5 text-amber-400" />
            ) : isMicListening ? (
              <Mic className="w-3.5 h-3.5 text-muted-blue-400" />
            ) : (
              <MicOff className="w-3.5 h-3.5 text-sam-text-muted" />
            )}
          </button>
        )}
      </div>
    </div>
  );
};
