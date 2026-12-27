import React, { useState } from "react";
import { Globe, UserCheck, XCircle, BookmarkCheck, ExternalLink } from "lucide-react";
import { focusBrowserWindow } from "../../services/api";

export interface BrowserCandidateProfile {
  profile_id: string;
  display_name?: string;
  kind?: string;
  is_default?: boolean;
  last_used_at?: number;
}

export interface BrowserPendingInteraction {
  interaction_id: string;
  task_id: string;
  goal_id?: string;
  question_type: string;
  question: string;
  waiting_for?: string;
  candidates?: BrowserCandidateProfile[];
  metadata?: Record<string, any>;
}

interface BrowserInteractionCardProps {
  interaction: BrowserPendingInteraction;
  onResolve: (payload: {
    interaction_id: string;
    task_id: string;
    profile_id?: string;
    remember_preference?: boolean;
    user_response: string;
  }) => void;
  isResolving?: boolean;
}

export const BrowserInteractionCard: React.FC<BrowserInteractionCardProps> = ({
  interaction,
  onResolve,
  isResolving = false,
}) => {
  const [rememberPreference, setRememberPreference] = useState(true);
  const [selectedProfile, setSelectedProfile] = useState<string>(
    interaction.candidates?.[0]?.profile_id || ""
  );

  const isProfileSelection =
    interaction.question_type === "PROFILE_SELECTION" &&
    Array.isArray(interaction.candidates) &&
    interaction.candidates.length > 0;
  const isSuspectedChallenge = interaction.question_type === "SUSPECTED_CHALLENGE";
  const handoffStatusLabel = (() => {
    const qt = String(interaction.question_type || "").toUpperCase();
    const meta = interaction.metadata || {};
    if (meta.emergency_stopped) return "EMERGENCY STOPPED";
    if (meta.cancelled) return "CANCELLED";
    if (meta.reacquiring) return "REACQUIRING";
    if (meta.capture_suspended || qt === "AUTH_REQUIRED" || qt === "SECURITY_WARNING") {
      return "OBSERVATION PAUSED";
    }
    return "WAITING FOR HUMAN INPUT";
  })();

  return (
    <div
      data-testid="browser-interaction-card"
      className="bg-graphite-850 border border-cyan-500/40 rounded-lg p-3.5 shadow-md text-sam-text-primary space-y-2.5"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2">
          <div className="p-1.5 rounded bg-cyan-950/70 text-cyan-300 border border-cyan-700/60">
            <Globe className="w-4 h-4" />
          </div>
          <div>
            <div className="text-xs font-semibold text-sam-text-primary">
              {isProfileSelection
                ? "Select Browser Automation Profile"
                : "Browser Action Required"}
            </div>
            <div className="text-[11px] font-mono text-sam-text-muted">
              Task: {interaction.task_id}
            </div>
          </div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <span className="text-[9px] font-mono px-1.5 py-0.5 rounded uppercase bg-cyan-950 text-cyan-300 border border-cyan-800">
            {interaction.question_type || "BROWSER_ACTION"}
          </span>
          <span
            data-testid="browser-handoff-status"
            className="text-[9px] font-mono px-1.5 py-0.5 rounded uppercase bg-amber-950/70 text-amber-300 border border-amber-800/70"
          >
            {handoffStatusLabel}
          </span>
        </div>
      </div>

      <p className="text-xs text-sam-text-secondary bg-graphite-900 rounded p-2 border border-graphite-750">
        {interaction.question}
      </p>

      {isProfileSelection ? (
        <div className="space-y-2">
          <div className="flex flex-wrap gap-2">
            {(interaction.candidates || []).map((prof) => {
              const active = selectedProfile === prof.profile_id;
              return (
                <button
                  key={prof.profile_id}
                  type="button"
                  disabled={isResolving}
                  onClick={() => setSelectedProfile(prof.profile_id)}
                  className={`px-2.5 py-1.5 rounded text-xs font-mono border transition ${
                    active
                      ? "bg-cyan-900/70 border-cyan-400 text-cyan-100"
                      : "bg-graphite-800 border-graphite-700 text-sam-text-secondary hover:border-cyan-600"
                  }`}
                >
                  {prof.display_name || prof.profile_id}
                </button>
              );
            })}
          </div>

          <label className="flex items-center gap-2 text-[11px] text-sam-text-muted cursor-pointer">
            <input
              type="checkbox"
              checked={rememberPreference}
              onChange={(e) => setRememberPreference(e.target.checked)}
              className="rounded border-graphite-600 bg-graphite-900"
            />
            <BookmarkCheck className="w-3.5 h-3.5 text-cyan-400" />
            <span>Remember preferred profile for future tasks</span>
          </label>

          <div className="flex justify-end gap-2 pt-1">
            <button
              type="button"
              disabled={isResolving || !selectedProfile}
              onClick={() =>
                onResolve({
                  interaction_id: interaction.interaction_id,
                  task_id: interaction.task_id,
                  profile_id: selectedProfile,
                  remember_preference: rememberPreference,
                  user_response: selectedProfile,
                })
              }
              className="px-3 py-1.5 rounded text-xs font-medium bg-cyan-700 hover:bg-cyan-600 text-white disabled:opacity-50"
            >
              Use Selected Profile
            </button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap justify-end gap-2 pt-1">
          <button
            type="button"
            disabled={isResolving}
            onClick={() => {
              focusBrowserWindow({ title_hint: interaction.metadata?.title }).catch(() => {});
            }}
            className="px-2.5 py-1.5 rounded text-xs font-medium bg-cyan-950/70 hover:bg-cyan-900/80 text-cyan-200 border border-cyan-700/70 flex items-center gap-1 disabled:opacity-50"
          >
            <ExternalLink className="w-3.5 h-3.5" />
            Bring Window Forward
          </button>
          <button
            type="button"
            disabled={isResolving}
            onClick={() =>
              onResolve({
                interaction_id: interaction.interaction_id,
                task_id: interaction.task_id,
                user_response: "Cancel",
              })
            }
            className="px-2.5 py-1.5 rounded text-xs font-medium bg-graphite-800 hover:bg-graphite-700 text-sam-text-secondary border border-graphite-700 flex items-center gap-1 disabled:opacity-50"
          >
            <XCircle className="w-3.5 h-3.5" />
            Cancel
          </button>
          {isSuspectedChallenge && (
            <button
              type="button"
              disabled={isResolving}
              onClick={() =>
                onResolve({
                  interaction_id: interaction.interaction_id,
                  task_id: interaction.task_id,
                  user_response: "DismissFalseAlert",
                })
              }
              className="px-2.5 py-1.5 rounded text-xs font-medium bg-amber-900/70 hover:bg-amber-800 text-amber-100 border border-amber-700 disabled:opacity-50"
            >
              Dismiss False Alert &amp; Recheck
            </button>
          )}
          <button
            type="button"
            disabled={isResolving}
            onClick={() =>
              onResolve({
                interaction_id: interaction.interaction_id,
                task_id: interaction.task_id,
                user_response: "Done",
              })
            }
            className="px-3 py-1.5 rounded text-xs font-medium bg-emerald-700 hover:bg-emerald-600 text-white flex items-center gap-1 disabled:opacity-50"
          >
            <UserCheck className="w-3.5 h-3.5" />
            Completed &amp; Resume
          </button>
        </div>
      )}
    </div>
  );
};
