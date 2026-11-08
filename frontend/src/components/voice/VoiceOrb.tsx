import React, { useEffect, useRef, useState } from "react";
import { GlassOrb3D } from "./GlassOrb3D";

export type VoiceState =
  | "IDLE"
  | "LISTENING"
  | "PROCESSING"
  | "SPEAKING"
  | "WAITING_FOR_APPROVAL"
  | "EXECUTING"
  | "MUTED"
  | "WAKE_DETECTED"
  | "INITIALIZING"
  | "PERMISSION_REQUIRED"
  | "ERROR"
  | "DISCONNECTED";

interface VoiceOrbProps {
  state: VoiceState;
  micLevel?: number; // 0.0 - 1.0
  ttsLevel?: number; // 0.0 - 1.0
  size?: number;     // Fallback diameter in px
  className?: string;
  force2D?: boolean;
}

function checkWebGLSupport(): boolean {
  try {
    const canvas = document.createElement("canvas");
    return Boolean(
      window.WebGLRenderingContext &&
        (canvas.getContext("webgl") || canvas.getContext("experimental-webgl"))
    );
  } catch {
    return false;
  }
}

export const VoiceOrb: React.FC<VoiceOrbProps> = ({
  state,
  micLevel = 0.0,
  ttsLevel = 0.0,
  size = 320,
  className = "",
  force2D = false,
}) => {
  const [hasWebGL, setHasWebGL] = useState<boolean>(true);

  useEffect(() => {
    setHasWebGL(checkWebGLSupport() && !force2D);
  }, [force2D]);

  if (hasWebGL) {
    return (
      <GlassOrb3D
        state={state}
        micLevel={micLevel}
        ttsLevel={ttsLevel}
        className={className}
      />
    );
  }

  return (
    <FallbackCanvasOrb
      state={state}
      micLevel={micLevel}
      ttsLevel={ttsLevel}
      size={size}
      className={className}
    />
  );
};

const FallbackCanvasOrb: React.FC<VoiceOrbProps> = ({
  state,
  micLevel = 0.0,
  ttsLevel = 0.0,
  size = 320,
  className = "",
}) => {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const animFrameIdRef = useRef<number | null>(null);
  const smoothLevelRef = useRef<number>(0.0);
  const phaseRef = useRef<number>(0.0);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let running = true;

    const render = () => {
      if (!running) return;

      const dpr = window.devicePixelRatio || 1;
      const width = size;
      const height = size;

      if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
        canvas.width = width * dpr;
        canvas.height = height * dpr;
      }

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, width, height);

      const centerX = width / 2;
      const centerY = height / 2;
      const baseRadius = size * 0.32;

      let targetLevel = 0.0;
      if (state === "LISTENING") {
        targetLevel = micLevel;
      } else if (state === "SPEAKING") {
        targetLevel = ttsLevel > 0 ? ttsLevel : 0.25;
      } else if (state === "PROCESSING") {
        targetLevel = 0.15;
      } else if (state === "EXECUTING") {
        targetLevel = 0.18;
      }

      smoothLevelRef.current += (targetLevel - smoothLevelRef.current) * 0.18;
      const curLevel = Math.max(0.0, Math.min(1.0, smoothLevelRef.current));

      const phaseSpeed =
        state === "PROCESSING" ? 0.05 :
        state === "SPEAKING" ? 0.04 :
        state === "LISTENING" ? 0.03 :
        state === "EXECUTING" ? 0.035 : 0.012;
      phaseRef.current += phaseSpeed;
      const phase = phaseRef.current;

      const breathe = Math.sin(phase) * (state === "IDLE" ? 3.0 : 1.5);
      const dynamicRadius = baseRadius + breathe + curLevel * 22.0;

      let coreColor = "#111720";
      let ringColor = "#527BAA";
      let ringAlpha = 0.28;
      let glowColor = "rgba(82, 123, 170, 0.18)";

      if (state === "DISCONNECTED") {
        coreColor = "#0A0D13";
        ringColor = "#4B5563";
        ringAlpha = 0.12;
        glowColor = "rgba(75, 85, 99, 0.05)";
      } else if (state === "MUTED") {
        coreColor = "#11151A";
        ringColor = "#29323E";
        ringAlpha = 0.15;
        glowColor = "rgba(41, 50, 62, 0.08)";
      } else if (state === "WAKE_DETECTED") {
        coreColor = "#172338";
        ringColor = "#6E9BCB";
        ringAlpha = 0.65;
        glowColor = "rgba(110, 155, 203, 0.40)";
      } else if (state === "INITIALIZING") {
        coreColor = "#11151A";
        ringColor = "#527EAD";
        ringAlpha = 0.25;
        glowColor = "rgba(82, 126, 173, 0.15)";
      } else if (state === "ERROR") {
        coreColor = "#1E1111";
        ringColor = "#F87171";
        ringAlpha = 0.35;
        glowColor = "rgba(248, 113, 113, 0.18)";
      } else if (state === "WAITING_FOR_APPROVAL") {
        coreColor = "#20180A";
        ringColor = "#FBBF24";
        ringAlpha = 0.40;
        glowColor = "rgba(251, 191, 36, 0.20)";
      } else if (state === "LISTENING") {
        coreColor = "#0F1622";
        ringColor = "#83B5E8";
        ringAlpha = 0.45 + curLevel * 0.4;
        glowColor = `rgba(131, 181, 232, ${0.15 + curLevel * 0.35})`;
      } else if (state === "SPEAKING") {
        coreColor = "#0D1726";
        ringColor = "#527BAA";
        ringAlpha = 0.40 + curLevel * 0.4;
        glowColor = `rgba(82, 123, 170, ${0.15 + curLevel * 0.35})`;
      } else if (state === "PROCESSING") {
        coreColor = "#111720";
        ringColor = "#527BAA";
        ringAlpha = 0.35;
        glowColor = "rgba(82, 123, 170, 0.22)";
      }

      // Outer glow
      const glowGradient = ctx.createRadialGradient(
        centerX, centerY, baseRadius * 0.5,
        centerX, centerY, baseRadius * 2.2
      );
      glowGradient.addColorStop(0, glowColor);
      glowGradient.addColorStop(1, "rgba(5, 7, 11, 0)");
      ctx.fillStyle = glowGradient;
      ctx.beginPath();
      ctx.arc(centerX, centerY, baseRadius * 2.2, 0, Math.PI * 2);
      ctx.fill();

      // Outer concentric rings
      const ringCount = 3;
      for (let i = 1; i <= ringCount; i++) {
        const ringSpacing = i * (10.0 + curLevel * 16.0);
        const ringRad = dynamicRadius + ringSpacing;
        const alpha = Math.max(0.04, (ringAlpha / i) * (0.8 + 0.2 * Math.sin(phase + i)));

        ctx.strokeStyle = ringColor;
        ctx.globalAlpha = alpha;
        ctx.lineWidth = 1.0;
        ctx.beginPath();
        ctx.arc(centerX, centerY, ringRad, 0, Math.PI * 2);
        ctx.stroke();
      }

      // Core Glass Body
      ctx.globalAlpha = 1.0;
      const sphereGradient = ctx.createRadialGradient(
        centerX - dynamicRadius * 0.25,
        centerY - dynamicRadius * 0.25,
        dynamicRadius * 0.1,
        centerX,
        centerY,
        dynamicRadius
      );
      sphereGradient.addColorStop(0, "#171E29");
      sphereGradient.addColorStop(0.65, coreColor);
      sphereGradient.addColorStop(1, "#05070B");

      ctx.fillStyle = sphereGradient;
      ctx.beginPath();
      ctx.arc(centerX, centerY, dynamicRadius, 0, Math.PI * 2);
      ctx.fill();

      // Edge Fresnel Rim
      ctx.strokeStyle = ringColor;
      ctx.globalAlpha = 0.55;
      ctx.lineWidth = 1.5;
      ctx.stroke();

      // Curvature Glint Highlight
      const highlightGrad = ctx.createRadialGradient(
        centerX - dynamicRadius * 0.32,
        centerY - dynamicRadius * 0.32,
        1,
        centerX - dynamicRadius * 0.32,
        centerY - dynamicRadius * 0.32,
        dynamicRadius * 0.45
      );
      highlightGrad.addColorStop(0, "rgba(232, 237, 244, 0.45)");
      highlightGrad.addColorStop(1, "rgba(232, 237, 244, 0)");

      ctx.fillStyle = highlightGrad;
      ctx.beginPath();
      ctx.arc(
        centerX - dynamicRadius * 0.32,
        centerY - dynamicRadius * 0.32,
        dynamicRadius * 0.45,
        0,
        Math.PI * 2
      );
      ctx.fill();

      ctx.restore();
      animFrameIdRef.current = requestAnimationFrame(render);
    };

    animFrameIdRef.current = requestAnimationFrame(render);

    return () => {
      running = false;
      if (animFrameIdRef.current) {
        cancelAnimationFrame(animFrameIdRef.current);
      }
    };
  }, [state, micLevel, ttsLevel, size]);

  return (
    <canvas
      ref={canvasRef}
      className={`select-none pointer-events-none ${className}`}
      style={{ width: size, height: size }}
    />
  );
};
