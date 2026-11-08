import React, { useEffect, useRef } from "react";
import { VoiceState } from "../voice/VoiceOrb";

export interface ParticleBackgroundProps {
  voiceState?: VoiceState;
  className?: string;
}

interface Particle {
  x: number;
  y: number;
  baseVx: number;
  baseVy: number;
  vx: number;
  vy: number;
  radius: number;
  baseAlpha: number;
  alpha: number;
  depthLayer: number; // 0: background, 1: midground, 2: foreground
  colorRgb: [number, number, number];
  wanderAngle: number;
  wanderSpeed: number;
}

// Design Palette Constants
const COLOR_PRIMARY: [number, number, number] = [82, 126, 173]; // #527EAD (Muted Blue)
const COLOR_SECONDARY: [number, number, number] = [110, 155, 203]; // #6E9BCB (Soft Blue-Grey)
const COLOR_HIGHLIGHT: [number, number, number] = [220, 230, 245]; // Cool White Highlight
const COLOR_AMBER: [number, number, number] = [251, 191, 36]; // Amber for warning / permission

// Configuration
const BASE_PARTICLE_DENSITY = 0.000035; // ~70 particles at 1920x1080
const MIN_PARTICLES = 40;
const MAX_PARTICLES = 85;
const MAX_CONNECT_DISTANCE = 80;
const CURSOR_INTERACTION_RADIUS = 120;
const CURSOR_REPEL_FORCE = 0.35;
const ORB_CORE_RADIUS = 120;
const ORB_OUTER_RADIUS = 260;

export const ParticleBackground: React.FC<ParticleBackgroundProps> = ({
  voiceState = "IDLE",
  className = "",
}) => {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  // Mutable refs to prevent React rerenders during 60 FPS animation
  const stateRef = useRef({
    voiceState,
    speedMultiplier: 1.0,
    targetSpeedMultiplier: 1.0,
    amberBlend: 0.0,
    targetAmberBlend: 0.0,
    pointerX: -1000,
    pointerY: -1000,
    isPointerActive: false,
    pointerDecayTimer: 0,
    reducedMotion: false,
    width: 0,
    height: 0,
    dpr: 1,
    time: 0,
  });

  // Keep stateRef up to date with voiceState prop without recreating canvas
  useEffect(() => {
    stateRef.current.voiceState = voiceState;

    switch (voiceState) {
      case "LISTENING":
        stateRef.current.targetSpeedMultiplier = 1.15;
        stateRef.current.targetAmberBlend = 0.0;
        break;
      case "WAKE_DETECTED":
        stateRef.current.targetSpeedMultiplier = 1.4;
        stateRef.current.targetAmberBlend = 0.0;
        break;
      case "PROCESSING":
        stateRef.current.targetSpeedMultiplier = 1.25;
        stateRef.current.targetAmberBlend = 0.0;
        break;
      case "SPEAKING":
        stateRef.current.targetSpeedMultiplier = 1.2;
        stateRef.current.targetAmberBlend = 0.0;
        break;
      case "MUTED":
        stateRef.current.targetSpeedMultiplier = 0.6;
        stateRef.current.targetAmberBlend = 0.0;
        break;
      case "WAITING_FOR_APPROVAL":
        stateRef.current.targetSpeedMultiplier = 0.9;
        stateRef.current.targetAmberBlend = 0.45;
        break;
      case "PERMISSION_REQUIRED":
        stateRef.current.targetSpeedMultiplier = 0.8;
        stateRef.current.targetAmberBlend = 0.35;
        break;
      default: // IDLE, EXECUTING, etc.
        stateRef.current.targetSpeedMultiplier = 1.0;
        stateRef.current.targetAmberBlend = 0.0;
        break;
    }
  }, [voiceState]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const container = containerRef.current;
    if (!canvas || !container) return;

    const ctx = canvas.getContext("2d", { alpha: true });
    if (!ctx) return;

    // Check prefers-reduced-motion
    const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    stateRef.current.reducedMotion = motionQuery.matches;
    const handleMotionChange = (e: MediaQueryListEvent) => {
      stateRef.current.reducedMotion = e.matches;
    };
    motionQuery.addEventListener("change", handleMotionChange);

    // Particles array (allocated once per resize)
    let particles: Particle[] = [];

    const initParticles = (width: number, height: number) => {
      const area = width * height;
      const count = Math.max(
        MIN_PARTICLES,
        Math.min(MAX_PARTICLES, Math.round(area * BASE_PARTICLE_DENSITY))
      );

      particles = new Array(count);

      for (let i = 0; i < count; i++) {
        // Distribute across 3 depth layers
        // 0: background (50%), 1: midground (35%), 2: foreground (15%)
        const randLayer = Math.random();
        let depthLayer = 0;
        let radius = 0.8 + Math.random() * 0.4;
        let baseAlpha = 0.14 + Math.random() * 0.1;
        let speed = 0.12 + Math.random() * 0.12;

        if (randLayer > 0.85) {
          depthLayer = 2;
          radius = 1.6 + Math.random() * 0.5;
          baseAlpha = 0.26 + Math.random() * 0.12;
          speed = 0.3 + Math.random() * 0.18;
        } else if (randLayer > 0.5) {
          depthLayer = 1;
          radius = 1.1 + Math.random() * 0.4;
          baseAlpha = 0.2 + Math.random() * 0.1;
          speed = 0.2 + Math.random() * 0.14;
        }

        // Color selection: 50% primary, 35% secondary, 15% highlight
        const colorRand = Math.random();
        let colorRgb: [number, number, number] = COLOR_PRIMARY;
        if (colorRand > 0.85) {
          colorRgb = COLOR_HIGHLIGHT;
        } else if (colorRand > 0.5) {
          colorRgb = COLOR_SECONDARY;
        }

        // Random initial velocity direction
        const angle = Math.random() * Math.PI * 2;
        const vx = Math.cos(angle) * speed;
        const vy = Math.sin(angle) * speed;

        particles[i] = {
          x: Math.random() * width,
          y: Math.random() * height,
          baseVx: vx,
          baseVy: vy,
          vx,
          vy,
          radius,
          baseAlpha,
          alpha: baseAlpha,
          depthLayer,
          colorRgb,
          wanderAngle: Math.random() * Math.PI * 2,
          wanderSpeed: 0.005 + Math.random() * 0.01,
        };
      }
    };

    // Resize handling with DPR capping at 2.0
    const updateSize = () => {
      const rect = container.getBoundingClientRect();
      const width = rect.width || window.innerWidth;
      const height = rect.height || window.innerHeight;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);

      stateRef.current.width = width;
      stateRef.current.height = height;
      stateRef.current.dpr = dpr;

      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;

      initParticles(width, height);
    };

    const resizeObserver = new ResizeObserver(() => updateSize());
    resizeObserver.observe(container);
    updateSize();

    // Pointer Interaction Handling (Window-level so canvas remains pointer-events: none)
    const handlePointerMove = (e: MouseEvent | PointerEvent) => {
      const rect = container.getBoundingClientRect();
      stateRef.current.pointerX = e.clientX - rect.left;
      stateRef.current.pointerY = e.clientY - rect.top;
      stateRef.current.isPointerActive = true;
      stateRef.current.pointerDecayTimer = 180; // ~3 seconds active after last move
    };

    const handlePointerLeave = () => {
      stateRef.current.isPointerActive = false;
      stateRef.current.pointerX = -1000;
      stateRef.current.pointerY = -1000;
    };

    window.addEventListener("pointermove", handlePointerMove, { passive: true });
    document.addEventListener("mouseleave", handlePointerLeave, { passive: true });

    // Animation Loop
    let animId = 0;
    let isRunning = true;

    // Handle tab visibility to pause animation and save CPU/battery
    const handleVisibilityChange = () => {
      if (document.hidden) {
        isRunning = false;
        cancelAnimationFrame(animId);
      } else {
        if (!isRunning) {
          isRunning = true;
          animId = requestAnimationFrame(render);
        }
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);

    const render = () => {
      if (!isRunning) return;

      const state = stateRef.current;
      const { width, height, dpr, reducedMotion } = state;

      if (width === 0 || height === 0) {
        animId = requestAnimationFrame(render);
        return;
      }

      state.time += 0.016;

      // Smooth lerp for state multipliers
      state.speedMultiplier +=
        (state.targetSpeedMultiplier - state.speedMultiplier) * 0.05;
      state.amberBlend +=
        (state.targetAmberBlend - state.amberBlend) * 0.05;

      // Pointer decay timer
      if (state.pointerDecayTimer > 0) {
        state.pointerDecayTimer--;
        if (state.pointerDecayTimer === 0) {
          state.isPointerActive = false;
        }
      }

      // Clear canvas
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);

      // Scale for DPR
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      // Stage & Orb Center Coordinates (subtle exclusion/attenuation zone)
      const orbCenterX = width * 0.5;
      const orbCenterY = height * 0.46; // Center matches the central orb stage

      const speedFactor = reducedMotion ? 0.0 : state.speedMultiplier;
      const pointerX = state.pointerX;
      const pointerY = state.pointerY;
      const hasPointer = state.isPointerActive && !reducedMotion;

      const count = particles.length;

      // 1. Update and Render Particles
      for (let i = 0; i < count; i++) {
        const p = particles[i];

        if (!reducedMotion) {
          // Organic wandering variation
          p.wanderAngle += p.wanderSpeed;
          const wanderX = Math.cos(p.wanderAngle) * 0.04;
          const wanderY = Math.sin(p.wanderAngle) * 0.04;

          // Pointer interaction physics (smooth repulsion & proximity highlight)
          let cursorOpacityBoost = 0;
          if (hasPointer) {
            const dx = p.x - pointerX;
            const dy = p.y - pointerY;
            const distSq = dx * dx + dy * dy;
            const radiusSq = CURSOR_INTERACTION_RADIUS * CURSOR_INTERACTION_RADIUS;

            if (distSq < radiusSq && distSq > 4) {
              const dist = Math.sqrt(distSq);
              const force = (1.0 - dist / CURSOR_INTERACTION_RADIUS) * CURSOR_REPEL_FORCE;
              p.vx += (dx / dist) * force;
              p.vy += (dy / dist) * force;
              cursorOpacityBoost = (1.0 - dist / CURSOR_INTERACTION_RADIUS) * 0.15;
            }
          }

          // Central Orb soft exclusion (gentle radial push if too close to core)
          const orbDx = p.x - orbCenterX;
          const orbDy = p.y - orbCenterY;
          const orbDistSq = orbDx * orbDx + orbDy * orbDy;
          if (orbDistSq < ORB_CORE_RADIUS * ORB_CORE_RADIUS && orbDistSq > 1) {
            const orbDist = Math.sqrt(orbDistSq);
            const corePush = (1.0 - orbDist / ORB_CORE_RADIUS) * 0.06;
            p.vx += (orbDx / orbDist) * corePush;
            p.vy += (orbDy / orbDist) * corePush;
          }

          // Damping toward base drift velocity
          p.vx = p.vx * 0.95 + (p.baseVx + wanderX) * 0.05;
          p.vy = p.vy * 0.95 + (p.baseVy + wanderY) * 0.05;

          // Position integration
          p.x += p.vx * speedFactor;
          p.y += p.vy * speedFactor;

          // Boundary wrapping with margin to avoid popping
          const margin = 24;
          if (p.x < -margin) p.x = width + margin;
          else if (p.x > width + margin) p.x = -margin;
          if (p.y < -margin) p.y = height + margin;
          else if (p.y > height + margin) p.y = -margin;

          // Proximity opacity blend
          p.alpha = Math.min(1.0, p.baseAlpha + cursorOpacityBoost);
        }

        // Orb exclusion attenuation: particles near the central orb become softer
        const orbDx = p.x - orbCenterX;
        const orbDy = p.y - orbCenterY;
        const orbDist = Math.sqrt(orbDx * orbDx + orbDy * orbDy);
        let orbAttenuation = 1.0;
        if (orbDist < ORB_OUTER_RADIUS) {
          // Smooth fade factor: down to 0.18 inside core, smoothly rising to 1.0 at outer perimeter
          orbAttenuation = 0.18 + 0.82 * Math.max(0, (orbDist - ORB_CORE_RADIUS) / (ORB_OUTER_RADIUS - ORB_CORE_RADIUS));
        }

        const finalAlpha = p.alpha * orbAttenuation;
        if (finalAlpha <= 0.01) continue;

        // Color blending with amber if in approval or permission state
        let r = p.colorRgb[0];
        let g = p.colorRgb[1];
        let b = p.colorRgb[2];

        if (state.amberBlend > 0.01 && (i % 3 === 0)) {
          r = Math.round(r * (1 - state.amberBlend) + COLOR_AMBER[0] * state.amberBlend);
          g = Math.round(g * (1 - state.amberBlend) + COLOR_AMBER[1] * state.amberBlend);
          b = Math.round(b * (1 - state.amberBlend) + COLOR_AMBER[2] * state.amberBlend);
        }

        // Draw particle
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.radius, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(${r}, ${g}, ${b}, ${finalAlpha.toFixed(3)})`;
        ctx.fill();
      }

      // 2. Subtle Inter-Particle Connecting Lines
      // Only between nearby particles in the same or adjacent depth layer
      if (!reducedMotion) {
        const connectDistSq = MAX_CONNECT_DISTANCE * MAX_CONNECT_DISTANCE;
        ctx.lineWidth = 0.75;

        for (let i = 0; i < count; i++) {
          const pi = particles[i];
          const orbDistI = Math.hypot(pi.x - orbCenterX, pi.y - orbCenterY);
          if (orbDistI < ORB_CORE_RADIUS + 20) continue; // Skip lines directly inside core

          let connections = 0;

          for (let j = i + 1; j < count; j++) {
            if (connections >= 2) break; // Restrain density so it never looks like a spider web

            const pj = particles[j];
            if (Math.abs(pi.depthLayer - pj.depthLayer) > 1) continue;

            const dx = pi.x - pj.x;
            const dy = pi.y - pj.y;
            const distSq = dx * dx + dy * dy;

            if (distSq < connectDistSq) {
              const dist = Math.sqrt(distSq);
              const lineAlpha = (1.0 - dist / MAX_CONNECT_DISTANCE) * 0.08 * (pi.alpha + pj.alpha) * 0.5;

              if (lineAlpha > 0.005) {
                ctx.beginPath();
                ctx.moveTo(pi.x, pi.y);
                ctx.lineTo(pj.x, pj.y);
                ctx.strokeStyle = `rgba(82, 126, 173, ${lineAlpha.toFixed(3)})`;
                ctx.stroke();
                connections++;
              }
            }
          }
        }
      }

      animId = requestAnimationFrame(render);
    };

    animId = requestAnimationFrame(render);

    // Cleanup on unmount
    return () => {
      isRunning = false;
      cancelAnimationFrame(animId);
      resizeObserver.disconnect();
      motionQuery.removeEventListener("change", handleMotionChange);
      window.removeEventListener("pointermove", handlePointerMove);
      document.removeEventListener("mouseleave", handlePointerLeave);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, []);

  return (
    <div
      ref={containerRef}
      className={`absolute inset-0 w-full h-full pointer-events-none select-none overflow-hidden z-0 ${className}`}
      aria-hidden="true"
    >
      <canvas
        ref={canvasRef}
        className="block w-full h-full pointer-events-none"
        aria-hidden="true"
      />
    </div>
  );
};

