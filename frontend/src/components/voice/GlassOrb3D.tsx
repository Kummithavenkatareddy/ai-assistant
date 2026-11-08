import React, { useEffect, useRef } from "react";
import * as THREE from "three";
import { VoiceState } from "./VoiceOrb";

interface GlassOrb3DProps {
  state: VoiceState;
  micLevel?: number; // 0.0 - 1.0
  ttsLevel?: number; // 0.0 - 1.0
  className?: string;
}

export const GlassOrb3D: React.FC<GlassOrb3DProps> = ({
  state,
  micLevel = 0.0,
  ttsLevel = 0.0,
  className = "",
}) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const animFrameRef = useRef<number | null>(null);

  // References to keep shader uniforms updated without re-creating scene
  const uniformsRef = useRef<{
    uTime: { value: number };
    uAudioLevel: { value: number };
    uState: { value: number }; // 0: IDLE, 1: LISTENING, 2: PROCESSING, 3: SPEAKING, 4: WAITING_FOR_APPROVAL, 5: ERROR, 6: DISCONNECTED
    uColorA: { value: THREE.Color };
    uColorB: { value: THREE.Color };
    uGlowIntensity: { value: number };
  }>({
    uTime: { value: 0 },
    uAudioLevel: { value: 0 },
    uState: { value: 0 },
    uColorA: { value: new THREE.Color(0x527ead) },
    uColorB: { value: new THREE.Color(0x6e9bcb) },
    uGlowIntensity: { value: 1.0 },
  });

  const smoothLevelRef = useRef<number>(0.0);
  const targetLevelRef = useRef<number>(0.0);

  // Map state to shader state enum and target colors
  useEffect(() => {
    let stateEnum = 0;
    let colA = new THREE.Color(0x527ead); // Muted Blue #527EAD
    let colB = new THREE.Color(0x6e9bcb); // Active Blue #6E9BCB
    let glow = 1.0;

    switch (state) {
      case "LISTENING":
        stateEnum = 1;
        colA = new THREE.Color(0x527ead);
        colB = new THREE.Color(0x8cb6e6);
        glow = 1.45;
        break;
      case "PROCESSING":
        stateEnum = 2;
        colA = new THREE.Color(0x3a5d85);
        colB = new THREE.Color(0x5d8bbd);
        glow = 1.3;
        break;
      case "SPEAKING":
        stateEnum = 3;
        colA = new THREE.Color(0x527ead);
        colB = new THREE.Color(0x6e9bcb);
        glow = 1.55;
        break;
      case "WAITING_FOR_APPROVAL":
        stateEnum = 4;
        colA = new THREE.Color(0xd97706);
        colB = new THREE.Color(0xfbbf24);
        glow = 1.3;
        break;
      case "ERROR":
        stateEnum = 5;
        colA = new THREE.Color(0xb91c1c);
        colB = new THREE.Color(0xf87171);
        glow = 1.2;
        break;
      case "DISCONNECTED":
        stateEnum = 6;
        colA = new THREE.Color(0x29323e);
        colB = new THREE.Color(0x384353);
        glow = 0.45;
        break;
      case "MUTED":
        stateEnum = 6;
        colA = new THREE.Color(0x1d242d);
        colB = new THREE.Color(0x29323e);
        glow = 0.3;
        break;
      case "WAKE_DETECTED":
        stateEnum = 1;
        colA = new THREE.Color(0x6e9bcb);
        colB = new THREE.Color(0xa5c9f3);
        glow = 1.8;
        break;
      case "INITIALIZING":
        stateEnum = 0;
        colA = new THREE.Color(0x29323e);
        colB = new THREE.Color(0x527ead);
        glow = 0.7;
        break;
      case "PERMISSION_REQUIRED":
        stateEnum = 4;
        colA = new THREE.Color(0x78350f);
        colB = new THREE.Color(0xd97706);
        glow = 1.0;
        break;
      case "EXECUTING":
        stateEnum = 2;
        colA = new THREE.Color(0x41678e);
        colB = new THREE.Color(0x6e9bcb);
        glow = 1.35;
        break;
      case "IDLE":
      default:
        stateEnum = 0;
        colA = new THREE.Color(0x32506f);
        colB = new THREE.Color(0x527ead);
        glow = 0.9;
        break;
    }

    uniformsRef.current.uState.value = stateEnum;
    uniformsRef.current.uColorA.value = colA;
    uniformsRef.current.uColorB.value = colB;
    uniformsRef.current.uGlowIntensity.value = glow;
  }, [state]);

  // Update target audio level based on active state
  useEffect(() => {
    if (state === "LISTENING") {
      targetLevelRef.current = Math.min(1.0, Math.max(0.0, micLevel));
    } else if (state === "WAKE_DETECTED") {
      targetLevelRef.current = 0.65;
    } else if (state === "SPEAKING") {
      targetLevelRef.current = Math.min(1.0, Math.max(0.0, ttsLevel > 0 ? ttsLevel : 0.25));
    } else if (state === "PROCESSING") {
      targetLevelRef.current = 0.2;
    } else if (state === "EXECUTING") {
      targetLevelRef.current = 0.25;
    } else {
      targetLevelRef.current = 0.0;
    }
  }, [state, micLevel, ttsLevel]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    // 1. Scene, Camera, Renderer
    const scene = new THREE.Scene();

    const width = container.clientWidth || 320;
    const height = container.clientHeight || 320;
    const camera = new THREE.PerspectiveCamera(40, width / height, 0.1, 100);
    camera.position.z = 4.2;

    const renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: true,
      powerPreference: "default",
    });
    renderer.setSize(width, height);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.05;

    container.appendChild(renderer.domElement);

    // 2. Vertex & Fragment Shaders for Realistic Glass Sphere
    const vertexShader = `
      uniform float uTime;
      uniform float uAudioLevel;
      uniform int uState;

      varying vec3 vNormal;
      varying vec3 vPosition;
      varying vec3 vViewPosition;
      varying float vDisplacement;

      // Simplex-style pseudo noise function
      vec3 mod289(vec3 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
      vec4 mod289(vec4 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
      vec4 permute(vec4 x) { return mod289(((x*34.0)+1.0)*x); }
      vec4 taylorInvSqrt(vec4 r) { return 1.79284291400159 - 0.85373472095314 * r; }

      float snoise(vec3 v) {
        const vec2 C = vec2(1.0/6.0, 1.0/3.0);
        const vec4 D = vec4(0.0, 0.5, 1.0, 2.0);
        vec3 i  = floor(v + dot(v, C.yyy));
        vec3 x0 = v - i + dot(i, C.xxx);
        vec3 g = step(x0.yzx, x0.xyz);
        vec3 l = 1.0 - g;
        vec3 i1 = min(g.xyz, l.zxy);
        vec3 i2 = max(g.xyz, l.zxy);
        vec3 x1 = x0 - i1 + C.xxx;
        vec3 x2 = x0 - i2 + C.yyy;
        vec3 x3 = x0 - D.yyy;
        i = mod289(i);
        vec4 p = permute(permute(permute(
                    i.z + vec4(0.0, i1.z, i2.z, 1.0))
                  + i.y + vec4(0.0, i1.y, i2.y, 1.0))
                  + i.x + vec4(0.0, i1.x, i2.x, 1.0));
        float n_ = 0.142857142857;
        vec3 ns = n_ * D.wyz - D.xzx;
        vec4 j = p - 49.0 * floor(p * ns.z * ns.z);
        vec4 x_ = floor(j * ns.z);
        vec4 y_ = floor(j - 7.0 * x_);
        vec4 x = x_ *ns.x + ns.yyyy;
        vec4 y = y_ *ns.x + ns.yyyy;
        vec4 h = 1.0 - abs(x) - abs(y);
        vec4 b0 = vec4(x.xy, y.xy);
        vec4 b1 = vec4(x.zw, y.zw);
        vec4 s0 = floor(b0)*2.0 + 1.0;
        vec4 s1 = floor(b1)*2.0 + 1.0;
        vec4 sh = -step(h, vec4(0.0));
        vec4 a0 = b0.xzyw + s0.xzyw*sh.xxyy;
        vec4 a1 = b1.xzyw + s1.xzyw*sh.zzww;
        vec3 p0 = vec3(a0.xy, h.x);
        vec3 p1 = vec3(a0.zw, h.y);
        vec3 p2 = vec3(a1.xy, h.z);
        vec3 p3 = vec3(a1.zw, h.w);
        vec4 norm = taylorInvSqrt(vec4(dot(p0,p0), dot(p1,p1), dot(p2, p2), dot(p3,p3)));
        p0 *= norm.x;
        p1 *= norm.y;
        p2 *= norm.z;
        p3 *= norm.w;
        vec4 m = max(0.6 - vec4(dot(x0,x0), dot(x1,x1), dot(x2,x2), dot(x3,x3)), 0.0);
        m = m * m;
        return 42.0 * dot(m*m, vec4(dot(p0,x0), dot(p1,x1), dot(p2,x2), dot(p3,x3)));
      }

      void main() {
        vNormal = normalize(normalMatrix * normal);
        vPosition = position;

        // Base gentle breathing
        float breathing = sin(uTime * 1.2) * 0.02;

        // Dynamic displacement driven by noise and audio amplitude
        float noiseFreq = 1.6;
        float noiseSpeed = uState == 1 ? 2.5 : (uState == 3 ? 3.0 : 1.2);
        float noiseVal = snoise(position * noiseFreq + vec3(uTime * noiseSpeed * 0.5));

        float dispAmp = 0.02 + breathing;
        if (uState == 1 || uState == 3) {
          // Responsive ripple displacement during listening and speaking
          dispAmp += uAudioLevel * 0.12 * (noiseVal * 0.5 + 0.5);
        } else if (uState == 2) {
          // Fluid shifting displacement during processing
          dispAmp += 0.035 * sin(uTime * 2.8 + position.y * 3.0);
        }

        vDisplacement = dispAmp;
        vec3 newPosition = position + normal * dispAmp;

        vec4 mvPosition = modelViewMatrix * vec4(newPosition, 1.0);
        vViewPosition = -mvPosition.xyz;
        gl_Position = projectionMatrix * mvPosition;
      }
    `;

    const fragmentShader = `
      uniform float uTime;
      uniform float uAudioLevel;
      uniform int uState;
      uniform vec3 uColorA;
      uniform vec3 uColorB;
      uniform float uGlowIntensity;

      varying vec3 vNormal;
      varying vec3 vPosition;
      varying vec3 vViewPosition;
      varying float vDisplacement;

      void main() {
        vec3 normal = normalize(vNormal);
        vec3 viewDir = normalize(vViewPosition);

        // 1. Fresnel Rim Effect (Glass Edge Illumination)
        float NdotV = max(dot(normal, viewDir), 0.0);
        float fresnel = pow(1.0 - NdotV, 3.2);

        // 2. Base Dark Obsidian/Graphite Glass Core
        // Translucent deep black with subtle charcoal depth
        vec3 coreDark = vec3(0.03, 0.04, 0.055);
        vec3 coreMid = vec3(0.07, 0.09, 0.12);
        vec3 baseColor = mix(coreDark, coreMid, pow(1.0 - NdotV, 1.8) * 0.4);

        // 3. Realistic Specular Highlights from Dual Lights
        vec3 lightDir1 = normalize(vec3(1.2, 1.8, 2.0));
        vec3 lightDir2 = normalize(vec3(-1.5, -0.8, 1.5));

        vec3 halfVec1 = normalize(lightDir1 + viewDir);
        vec3 halfVec2 = normalize(lightDir2 + viewDir);

        float spec1 = pow(max(dot(normal, halfVec1), 0.0), 32.0) * 0.9;
        float spec2 = pow(max(dot(normal, halfVec2), 0.0), 24.0) * 0.35;
        vec3 specularGlint = vec3(0.92, 0.95, 1.0) * (spec1 + spec2);

        // 4. State-Reactive Internal Swirl and Illumination
        vec3 accentColor = mix(uColorA, uColorB, 0.5 + 0.5 * sin(uTime * 1.5 + vPosition.y * 2.0));

        // Processing internal rotational energy
        float internalFlow = 0.0;
        if (uState == 2) {
          internalFlow = sin(vPosition.x * 3.0 + uTime * 3.5) * cos(vPosition.y * 3.0 + uTime * 2.5);
          internalFlow = max(0.0, internalFlow) * 0.4;
        }

        // Active speech/listening glow modulation
        float reactiveGlow = fresnel * (0.6 + uAudioLevel * 0.8) * uGlowIntensity;
        reactiveGlow += internalFlow;

        vec3 rimGlow = accentColor * reactiveGlow;

        // 5. Inner Core Depth Gradient
        float innerGlow = pow(1.0 - NdotV, 5.0) * 0.25 * uGlowIntensity;
        vec3 innerLight = uColorB * innerGlow;

        // Combine glass body, specular reflections, rim fresnel and inner glow
        vec3 finalColor = baseColor + rimGlow + innerLight + specularGlint;

        // Controlled alpha for smooth glass edge falloff
        float alpha = 0.88 + fresnel * 0.12;
        if (uState == 6) {
          alpha = 0.75; // Dimmer when disconnected
        }

        gl_FragColor = vec4(finalColor, alpha);
      }
    `;

    // 3. Sphere Mesh with Custom Glass ShaderMaterial
    const geometry = new THREE.SphereGeometry(1.25, 96, 96);
    const material = new THREE.ShaderMaterial({
      vertexShader,
      fragmentShader,
      uniforms: {
        uTime: uniformsRef.current.uTime,
        uAudioLevel: uniformsRef.current.uAudioLevel,
        uState: uniformsRef.current.uState,
        uColorA: uniformsRef.current.uColorA,
        uColorB: uniformsRef.current.uColorB,
        uGlowIntensity: uniformsRef.current.uGlowIntensity,
      },
      transparent: true,
      depthWrite: true,
    });

    const sphereMesh = new THREE.Mesh(geometry, material);
    scene.add(sphereMesh);

    // Subtle ambient light to keep Three.js context balanced
    const ambientLight = new THREE.AmbientLight(0xffffff, 0.2);
    scene.add(ambientLight);

    // Check for reduced motion preference
    const prefersReducedMotion =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    // 4. Smooth Animation Loop
    let lastTime = performance.now();
    let isRunning = true;

    const animate = (currentTime: number) => {
      if (!isRunning) return;

      const delta = (currentTime - lastTime) / 1000;
      lastTime = currentTime;

      // Update shader time (slowed down if reduced motion requested)
      uniformsRef.current.uTime.value += prefersReducedMotion ? delta * 0.25 : delta;

      // Smooth audio level easing
      smoothLevelRef.current += (targetLevelRef.current - smoothLevelRef.current) * 0.18;
      uniformsRef.current.uAudioLevel.value = Math.max(0.0, Math.min(1.0, smoothLevelRef.current));

      // Very subtle gentle axial rotation for natural volume (disabled if reduced motion)
      if (!prefersReducedMotion) {
        const rotSpeed = uniformsRef.current.uState.value === 2 ? 0.4 : 0.08;
        sphereMesh.rotation.y += delta * rotSpeed;
        sphereMesh.rotation.x += delta * (rotSpeed * 0.35);
      }

      renderer.render(scene, camera);
      animFrameRef.current = requestAnimationFrame(animate);
    };

    animFrameRef.current = requestAnimationFrame(animate);

    // Context loss handling
    const handleContextLost = (e: Event) => {
      e.preventDefault();
      isRunning = false;
      if (animFrameRef.current) {
        cancelAnimationFrame(animFrameRef.current);
      }
    };

    const handleContextRestored = () => {
      isRunning = true;
      lastTime = performance.now();
      animFrameRef.current = requestAnimationFrame(animate);
    };

    const canvas = renderer.domElement;
    canvas.addEventListener("webglcontextlost", handleContextLost);
    canvas.addEventListener("webglcontextrestored", handleContextRestored);

    // 5. Resize Observer for dynamic responsive scaling
    const handleResize = () => {
      if (!container) return;
      const newWidth = container.clientWidth;
      const newHeight = container.clientHeight;
      if (newWidth === 0 || newHeight === 0) return;

      camera.aspect = newWidth / newHeight;
      camera.updateProjectionMatrix();
      renderer.setSize(newWidth, newHeight);
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    };

    const resizeObserver = new ResizeObserver(handleResize);
    resizeObserver.observe(container);

    // 6. Cleanup on unmount
    return () => {
      isRunning = false;
      if (animFrameRef.current) {
        cancelAnimationFrame(animFrameRef.current);
      }
      canvas.removeEventListener("webglcontextlost", handleContextLost);
      canvas.removeEventListener("webglcontextrestored", handleContextRestored);
      resizeObserver.disconnect();
      if (renderer.domElement && container.contains(renderer.domElement)) {
        container.removeChild(renderer.domElement);
      }
      geometry.dispose();
      material.dispose();
      renderer.dispose();
    };
  }, []);

  return (
    <div
      ref={containerRef}
      className={`relative flex items-center justify-center overflow-hidden pointer-events-none select-none ${className}`}
      style={{ width: "100%", height: "100%", minHeight: "260px" }}
    />
  );
};

