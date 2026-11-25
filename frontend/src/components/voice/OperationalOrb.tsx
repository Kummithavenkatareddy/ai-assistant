import { memo, useEffect, useState } from "react";
import { ThinkingOrb } from "thinking-orbs";
import type { OrbPresentation } from "../../state/orbPresentation";

export const OperationalOrb = memo(function OperationalOrb({ presentation: p, onApproval }: {
  presentation: OrbPresentation; onApproval: () => void;
}) {
  const [paused, setPaused] = useState(() => document.hidden || window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  useEffect(() => {
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setPaused(document.hidden || media.matches);
    media.addEventListener("change", update);
    document.addEventListener("visibilitychange", update);
    return () => { media.removeEventListener("change", update); document.removeEventListener("visibilitychange", update); };
  }, []);
  return <section className="sam-operational-orb" data-severity={p.severity} aria-label="SAM live activity">
    <div className="sam-orb-stage">
      <ThinkingOrb state={p.animation} size={64} theme="dark" paused={paused} aria-label={p.label} />
    </div>
    <div role="status" aria-live="polite" aria-atomic="true" className="sam-orb-status">
      <h2><span aria-hidden="true">{p.severity === "approval" ? "◇ " : p.severity === "error" ? "! " : p.severity === "warning" ? "△ " : ""}</span>{p.label}</h2>
      <p className="sam-orb-agent">{p.agent}</p>
      {p.activity !== p.label && <p>{p.activity}</p>}
      {p.progress && <p>Step {p.progress.current} of {p.progress.total}</p>}
    </div>
    {p.approvalRequired && <button className="sam-orb-approval" onClick={onApproval}>Review approval</button>}
    {p.background.length > 0 && <details className="sam-orb-background">
      <summary>{p.background.length} other active {p.background.length === 1 ? "task" : "tasks"}</summary>
      <ul>{p.background.map(t => <li key={t.taskId}>{t.label} · {t.taskId.slice(-8)}</li>)}</ul>
    </details>}
  </section>;
});
