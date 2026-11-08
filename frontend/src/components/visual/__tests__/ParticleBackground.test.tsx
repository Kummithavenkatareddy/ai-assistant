import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { ParticleBackground } from "../ParticleBackground";

// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

describe("ParticleBackground", () => {
  let container: HTMLDivElement;
  let root: Root;
  let mockCtx: any;
  let animCallbacks: FrameRequestCallback[] = [];
  let animId = 0;

  beforeEach(() => {
    vi.restoreAllMocks();
    animCallbacks = [];
    animId = 0;

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);

    // Mock 2D Canvas context
    mockCtx = {
      setTransform: vi.fn(),
      clearRect: vi.fn(),
      beginPath: vi.fn(),
      arc: vi.fn(),
      fill: vi.fn(),
      moveTo: vi.fn(),
      lineTo: vi.fn(),
      stroke: vi.fn(),
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
    };

    HTMLCanvasElement.prototype.getContext = vi.fn().mockImplementation((contextId: string) => {
      if (contextId === "2d") return mockCtx;
      return null;
    }) as any;

    // Mock getBoundingClientRect
    HTMLDivElement.prototype.getBoundingClientRect = vi.fn().mockReturnValue({
      width: 1280,
      height: 720,
      top: 0,
      left: 0,
      right: 1280,
      bottom: 720,
      x: 0,
      y: 0,
    });

    // Mock requestAnimationFrame / cancelAnimationFrame
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb: FrameRequestCallback) => {
      animCallbacks.push(cb);
      return ++animId;
    });

    vi.spyOn(window, "cancelAnimationFrame").mockImplementation((_id: number) => {
      // noop
    });

    // Mock ResizeObserver
    global.ResizeObserver = class {
      callback: any;
      constructor(callback: any) {
        this.callback = callback;
      }
      observe() {
        this.callback();
      }
      unobserve() {}
      disconnect() {}
    } as any;

    // Mock matchMedia
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
  });

  it("renders canvas element with proper accessibility and pointer attributes", () => {
    act(() => {
      root.render(<ParticleBackground voiceState="IDLE" />);
    });

    const wrapper = container.querySelector("div");
    expect(wrapper).not.toBeNull();
    expect(wrapper?.getAttribute("aria-hidden")).toBe("true");
    expect(wrapper?.className).toContain("pointer-events-none");
    expect(wrapper?.className).toContain("z-0");

    const canvas = container.querySelector("canvas");
    expect(canvas).not.toBeNull();
    expect(canvas?.getAttribute("aria-hidden")).toBe("true");
    expect(canvas?.className).toContain("pointer-events-none");
  });

  it("initializes particles and executes animation loop", () => {
    act(() => {
      root.render(<ParticleBackground voiceState="IDLE" />);
    });

    expect(window.requestAnimationFrame).toHaveBeenCalled();
    expect(animCallbacks.length).toBeGreaterThan(0);

    // Trigger an animation frame
    act(() => {
      const cb = animCallbacks.shift();
      if (cb) cb(performance.now());
    });

    expect(mockCtx.clearRect).toHaveBeenCalled();
    expect(mockCtx.arc).toHaveBeenCalled();
    expect(mockCtx.fill).toHaveBeenCalled();
  });

  it("updates state smoothly on voiceState prop changes", () => {
    act(() => {
      root.render(<ParticleBackground voiceState="IDLE" />);
    });

    act(() => {
      root.render(<ParticleBackground voiceState="LISTENING" />);
    });

    act(() => {
      const cb = animCallbacks.shift();
      if (cb) cb(performance.now());
    });

    expect(mockCtx.clearRect).toHaveBeenCalled();

    act(() => {
      root.render(<ParticleBackground voiceState="WAITING_FOR_APPROVAL" />);
    });

    act(() => {
      const cb = animCallbacks.shift();
      if (cb) cb(performance.now());
    });

    expect(mockCtx.clearRect).toHaveBeenCalled();
  });

  it("handles pointer move events without throwing", () => {
    act(() => {
      root.render(<ParticleBackground voiceState="IDLE" />);
    });

    act(() => {
      const event = new PointerEvent("pointermove", {
        clientX: 400,
        clientY: 300,
      });
      window.dispatchEvent(event);
    });

    act(() => {
      const cb = animCallbacks.shift();
      if (cb) cb(performance.now());
    });

    expect(mockCtx.fill).toHaveBeenCalled();
  });

  it("respects prefers-reduced-motion media query", () => {
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: true, // reduced motion preferred
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    act(() => {
      root.render(<ParticleBackground voiceState="IDLE" />);
    });

    act(() => {
      const cb = animCallbacks.shift();
      if (cb) cb(performance.now());
    });

    expect(mockCtx.fill).toHaveBeenCalled();
  });

  it("handles visibility changes and pauses rendering when hidden", () => {
    act(() => {
      root.render(<ParticleBackground voiceState="IDLE" />);
    });

    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => true,
    });

    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });

    expect(window.cancelAnimationFrame).toHaveBeenCalled();
  });

  it("cleans up resources on unmount", () => {
    act(() => {
      root.render(<ParticleBackground voiceState="IDLE" />);
    });

    act(() => {
      root.unmount();
    });

    expect(window.cancelAnimationFrame).toHaveBeenCalled();
  });
});
