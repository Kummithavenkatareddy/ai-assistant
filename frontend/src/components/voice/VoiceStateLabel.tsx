import React from "react";
import { VoiceState } from "./VoiceOrb";
import { Mic, MicOff, Volume2, Cpu, AlertCircle, ShieldAlert, Sparkles, Loader2 } from "lucide-react";

interface VoiceStateLabelProps {
  state: VoiceState;
  activeTaskTitle?: string | null;
  deviceLabel?: string;
  isMicActive?: boolean;
}

export const VoiceStateLabel: React.FC<VoiceStateLabelProps> = ({
  state,
  activeTaskTitle,
  deviceLabel = "Microphone (Exclusive)",
  isMicActive = true,
}) => {
  const getStatusConfig = (st: VoiceState) => {
    switch (st) {
      case "LISTENING":
        return {
          label: "Listening",
          textColor: "text-muted-blue-400",
          dotColor: "bg-muted-blue-400 animate-pulse",
          icon: <Mic className="w-3.5 h-3.5 text-muted-blue-400" />,
        };
      case "PROCESSING":
        return {
          label: "Thinking",
          textColor: "text-muted-blue-400",
          dotColor: "bg-muted-blue-500 animate-pulse",
          icon: <Cpu className="w-3.5 h-3.5 text-muted-blue-400" />,
        };
      case "SPEAKING":
        return {
          label: "Speaking",
          textColor: "text-muted-blue-400",
          dotColor: "bg-muted-blue-400",
          icon: <Volume2 className="w-3.5 h-3.5 text-muted-blue-400" />,
        };
      case "WAITING_FOR_APPROVAL":
        return {
          label: "Waiting for Approval",
          textColor: "text-amber-400",
          dotColor: "bg-amber-400",
          icon: <ShieldAlert className="w-3.5 h-3.5 text-amber-400" />,
        };
      case "EXECUTING":
        return {
          label: "Executing Task",
          textColor: "text-muted-blue-400",
          dotColor: "bg-muted-blue-500",
          icon: <Cpu className="w-3.5 h-3.5 text-muted-blue-400" />,
        };
      case "ERROR":
        return {
          label: "Error",
          textColor: "text-rose-400",
          dotColor: "bg-rose-400",
          icon: <AlertCircle className="w-3.5 h-3.5 text-rose-400" />,
        };
      case "DISCONNECTED":
        return {
          label: "Disconnected",
          textColor: "text-sam-text-muted",
          dotColor: "bg-graphite-600",
          icon: <Mic className="w-3.5 h-3.5 text-sam-text-muted" />,
        };
      case "MUTED":
        return {
          label: "Microphone Muted",
          textColor: "text-sam-text-muted",
          dotColor: "bg-graphite-600",
          icon: <MicOff className="w-3.5 h-3.5 text-sam-text-muted" />,
        };
      case "WAKE_DETECTED":
        return {
          label: "Wake Word Detected",
          textColor: "text-muted-blue-400",
          dotColor: "bg-muted-blue-400 animate-pulse",
          icon: <Sparkles className="w-3.5 h-3.5 text-muted-blue-400" />,
        };
      case "INITIALIZING":
        return {
          label: "Initializing Audio",
          textColor: "text-muted-blue-400",
          dotColor: "bg-muted-blue-500",
          icon: <Loader2 className="w-3.5 h-3.5 text-muted-blue-400 animate-spin" />,
        };
      case "PERMISSION_REQUIRED":
        return {
          label: "Microphone Access Required",
          textColor: "text-amber-400",
          dotColor: "bg-amber-400",
          icon: <MicOff className="w-3.5 h-3.5 text-amber-400" />,
        };
      case "IDLE":
      default:
        return {
          label: "Ready",
          textColor: "text-sam-text-secondary",
          dotColor: "bg-muted-blue-600",
          icon: <Mic className="w-3.5 h-3.5 text-sam-text-muted" />,
        };
    }
  };

  const conf = getStatusConfig(state);

  return (
    <div className="flex flex-col items-center justify-center text-center space-y-1.5 select-none">
      <div className="flex items-center gap-2 px-3 py-1 rounded-full bg-graphite-900 border border-graphite-700">
        <span className={`w-2 h-2 rounded-full ${conf.dotColor}`} />
        <span className={`text-xs font-medium tracking-wide uppercase font-mono ${conf.textColor}`}>
          {conf.label}
        </span>
      </div>

      {activeTaskTitle ? (
        <p className="text-xs text-sam-text-primary font-medium max-w-md truncate">
          {activeTaskTitle}
        </p>
      ) : (
        <div className="flex items-center gap-3 text-[11px] text-sam-text-muted">
          <span className="flex items-center gap-1">
            {conf.icon}
            {isMicActive ? deviceLabel : "Microphone Idle"}
          </span>
          <span>•</span>
          <span>Kokoro TTS</span>
        </div>
      )}
    </div>
  );
};

