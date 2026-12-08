import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { OperationalOrb } from "./OperationalOrb";
import { selectOrbPresentation } from "../../state/orbPresentation";
vi.mock("thinking-orbs", () => ({ ThinkingOrb: (props: any) => <canvas data-paused={String(props.paused)} aria-label={props["aria-label"]} /> }));
// @ts-ignore React test environment marker
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
it("pauses for reduced motion and hidden windows, preserves accessible approval controls", async () => {
  let matches = true;
  let changed = () => {};
  vi.stubGlobal("matchMedia", () => ({ get matches() { return matches; }, addEventListener: (_: string, cb: () => void) => { changed = cb; }, removeEventListener: vi.fn() }));
  const container = document.createElement("div");
  const root = createRoot(container);
  const review = vi.fn();
  const p = selectOrbPresentation({ tasks: [], connected: true, synchronized: true, approvalTaskIds: ["a"], listening: false, speaking: false, systemState: "IDLE", voiceState: "IDLE" });
  try {
    await act(async () => root.render(<OperationalOrb presentation={p} onApproval={review} />));
    expect(container.querySelector("canvas")?.dataset.paused).toBe("true");
    expect(container.querySelector("section")?.dataset.severity).toBe("approval");
    expect(container.querySelector('[role="status"]')?.textContent).toContain("Approval required");
    await act(async () => container.querySelector("button")!.click());
    expect(review).toHaveBeenCalledOnce();
    Object.defineProperty(document, "hidden", { configurable: true, value: false });
    matches = false;
    await act(async () => changed());
    expect(container.querySelector("canvas")?.dataset.paused).toBe("false");
    Object.defineProperty(document, "hidden", { configurable: true, value: true });
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    expect(container.querySelector("canvas")?.dataset.paused).toBe("true");
  } finally {
    await act(async () => root.unmount());
    delete (document as any).hidden;
    vi.unstubAllGlobals();
  }
});
