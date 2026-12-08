import React, { useEffect, useRef } from "react";
import { UserEventPayload } from "../../types/events";
import { User, Bot, AlertTriangle, CheckCircle, Clock, Paperclip } from "lucide-react";
import { formatConversationContent } from "../../utils/formatters";

interface MessageListProps {
  events: UserEventPayload[];
}

export const MessageList: React.FC<MessageListProps> = ({ events }) => {
  const bottomRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const userScrolledUpRef = useRef<boolean>(false);

  // Filter conversation events
  const conversationEvents = events.filter((e) =>
    ["USER_MESSAGE", "SAM_RESPONSE", "TASK_COMPLETED", "TASK_FAILED"].includes(e.type)
  );

  const handleScroll = () => {
    if (!containerRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = containerRef.current;
    // If user is near bottom (within 80px), allow auto-scrolling; otherwise, don't hijack scroll
    const isAtBottom = scrollHeight - scrollTop - clientHeight < 80;
    userScrolledUpRef.current = !isAtBottom;
  };

  useEffect(() => {
    if (!userScrolledUpRef.current) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [conversationEvents.length]);

  return (
    <div
      ref={containerRef}
      onScroll={handleScroll}
      className="flex-1 overflow-y-auto p-4 space-y-3.5"
    >
      {conversationEvents.length === 0 ? (
        <div className="h-full flex flex-col items-center justify-center text-sam-text-muted space-y-2 select-none">
          <Bot className="w-8 h-8 text-sam-text-muted stroke-1" />
          <p className="text-sm font-medium text-sam-text-secondary">How can SAM assist you today?</p>
          <p className="text-xs text-sam-text-muted">Type a prompt, attach files, or speak via your microphone.</p>
        </div>
      ) : (
        conversationEvents.map((ev, idx) => {
          const isUser = ev.type === "USER_MESSAGE";
          const isSuccess = ev.type === "TASK_COMPLETED";
          const isFailed = ev.type === "TASK_FAILED";
          const formattedText = formatConversationContent(ev.content, ev.type);

          return (
            <div
              key={ev.event_id || idx}
              className={`flex items-start gap-2.5 ${
                isUser ? "flex-row-reverse" : "flex-row"
              }`}
            >
              {/* Role Avatar */}
              <div
                className={`w-6 h-6 rounded flex items-center justify-center text-[11px] shrink-0 font-mono ${
                  isUser
                    ? "bg-muted-blue-600 text-white"
                    : isSuccess
                    ? "bg-emerald-900/60 text-emerald-400 border border-emerald-800/40"
                    : isFailed
                    ? "bg-rose-950 text-rose-400 border border-rose-900/50"
                    : "bg-graphite-800 text-muted-blue-400 border border-graphite-700"
                }`}
              >
                {isUser ? (
                  <User className="w-3 h-3" />
                ) : isSuccess ? (
                  <CheckCircle className="w-3 h-3" />
                ) : isFailed ? (
                  <AlertTriangle className="w-3 h-3" />
                ) : (
                  <Bot className="w-3 h-3" />
                )}
              </div>

              {/* Message Bubble */}
              <div
                className={`max-w-[82%] rounded-lg px-3.5 py-2 text-xs leading-relaxed transition-colors ${
                  isUser
                    ? "bg-graphite-800 text-sam-text-primary border border-graphite-700 rounded-tr-none"
                    : isSuccess
                    ? "bg-status-success-bg text-emerald-200 border border-status-success-border rounded-tl-none"
                    : isFailed
                    ? "bg-status-error-bg text-rose-200 border border-status-error-border rounded-tl-none"
                    : "bg-graphite-900 text-sam-text-primary border border-graphite-700 rounded-tl-none"
                }`}
              >
                <div className="flex items-center justify-between gap-4 mb-1">
                  <span className="text-[10px] font-mono font-medium text-sam-text-muted uppercase">
                    {isUser ? "You" : isSuccess ? "Success" : isFailed ? "Error" : "SAM"}
                  </span>
                  <span className="text-[10px] font-mono text-sam-text-muted flex items-center gap-1">
                    <Clock className="w-2.5 h-2.5" />
                    {ev.time_str || new Date().toLocaleTimeString()}
                  </span>
                </div>

                <div className="whitespace-pre-wrap break-words">{formattedText}</div>

                {/* Attachments */}
                {ev.metadata?.attachments && ev.metadata.attachments.length > 0 && (
                  <div className="mt-2 pt-1.5 border-t border-graphite-700 flex flex-wrap gap-1.5">
                    {ev.metadata.attachments.map((att: string, aIdx: number) => (
                      <span
                        key={aIdx}
                        className="text-[10px] font-mono px-2 py-0.5 rounded bg-graphite-850 text-sam-text-secondary border border-graphite-700 flex items-center gap-1"
                      >
                        <Paperclip className="w-2.5 h-2.5 text-muted-blue-400" />
                        {att.split(/[\\/]/).pop()}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          );
        })
      )}
      <div ref={bottomRef} />
    </div>
  );
};
