import { useEffect, useState } from "react";
import { fetchTasks } from "../services/api";
import { webSocketService } from "../services/websocketService";
import { isTaskSnapshot, mergeTaskSnapshots } from "../state/orbPresentation";
import type { CanonicalTaskItem } from "../types/tasks";

export function useTaskActivity(connected: boolean) {
  const [tasks, setTasks] = useState<CanonicalTaskItem[]>([]);
  const [synchronized, setSynchronized] = useState(false);
  useEffect(() => {
    let alive = true;
    let busy = false;
    setSynchronized(false);
    const refresh = async () => {
      if (!connected || busy) return;
      busy = true;
      try {
        // Active records are fetched independently so history cannot hide running work.
        const [active, recent] = await Promise.all([fetchTasks("ACTIVE", undefined, 200), fetchTasks(undefined, undefined, 50)]);
        if (alive) {
          if (!Array.isArray(recent.tasks) || !Array.isArray(active.tasks) ||
              ![...recent.tasks, ...active.tasks].every(isTaskSnapshot) || active.tasks.length >= 200) {
            setSynchronized(false);
            return;
          }
          setTasks(prev => mergeTaskSnapshots(prev, [...recent.tasks, ...active.tasks]));
          setSynchronized(true);
        }
      } catch { if (alive) setSynchronized(false); }
      finally { busy = false; }
    };
    const unsubscribe = webSocketService.subscribeMessages(message => {
      if (message.type === "INITIAL_STATE" || message.type === "INITIAL_SNAPSHOT" || message.type === "SYNC_REQUIRED") {
        const snapshots = message.tasks;
        if (Array.isArray(snapshots) && snapshots.every(isTaskSnapshot)) {
          setTasks(prev => mergeTaskSnapshots(prev, snapshots));
          setSynchronized(true);
        }
        void refresh();
      } else if (message.task_snapshot) {
        setTasks(prev => mergeTaskSnapshots(prev, [message.task_snapshot]));
      }
    });
    void refresh();
    // Covers canonical transitions that do not emit a bus event (never poll without valid connection).
    const interval = window.setInterval(() => { if (!document.hidden && connected) void refresh(); }, 2500);
    return () => { alive = false; unsubscribe(); clearInterval(interval); };
  }, [connected]);
  return { tasks, synchronized };
}
