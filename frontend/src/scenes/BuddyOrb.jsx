import { useRef, useMemo } from 'react';
import { useFrame } from '@react-three/fiber';
import * as THREE from 'three';
import { useAssistantStore } from '../state/useAssistantStore';

// Custom GLSL shader definition
const BuddyShader = {
  uniforms: {
    uTime: { value: 0 },
    uAmplitude: { value: 0 },
    uState: { value: 0 }, // 0: IDLE, 1: LISTENING, 2: THINKING, 3: EXECUTING, 4: SPEAKING
    uColor: { value: new THREE.Color('#0088cc') }
  },
  vertexShader: `
    uniform float uTime;
    uniform float uAmplitude;
    uniform float uState;
    
    varying vec3 vNormal;
    varying vec3 vPosition;
    varying float vNoise;
    
    // Classic 3D Perlin Noise by Stefan Gustavson
    vec4 permute(vec4 x){return mod(((x*34.0)+1.0)*x, 289.0);}
    vec4 taylorInvSqrt(vec4 r){return 1.79284291400159 - 0.85373472095314 * r;}
    vec3 fade(vec3 t) {return t*t*t*(t*(t*6.0-15.0)+10.0);}
    
    float noise(vec3 P){
      vec3 Pi0 = floor(P);
      vec3 Pi1 = Pi0 + vec3(1.0);
      Pi0 = mod(Pi0, 289.0);
      Pi1 = mod(Pi1, 289.0);
      vec3 Pf0 = fract(P);
      vec3 Pf1 = Pf0 - vec3(1.0);
      vec4 ix = vec4(Pi0.x, Pi1.x, Pi0.x, Pi1.x);
      vec4 iy = vec4(Pi0.yy, Pi1.yy);
      vec4 iz = vec4(Pi0.zzzz);
      vec4 ip1 = vec4(Pi1.zzzz);
      
      vec4 ixy = permute(permute(ix) + iy);
      vec4 ixy0 = permute(ixy + iz);
      vec4 ixy1 = permute(ixy + ip1);
      
      vec4 k1 = permute(ixy0/7.0);
      vec4 k2 = permute(ixy0 - 7.0*k1);
      vec4 k3 = permute(ixy1/7.0);
      vec4 k4 = permute(ixy1 - 7.0*k3);
      
      vec4 Ox = fract(k1*0.14285714285);
      vec4 Oy = fract(k2*0.14285714285);
      vec4 Oz = fract(k3*0.14285714285);
      vec4 Ow = fract(k4*0.14285714285);
      
      vec4 dx = Ox - 0.5;
      vec4 dy = Oy - 0.5;
      vec4 dz = Oz - 0.5;
      vec4 dw = Ow - 0.5;
      
      vec4 tx = floor(dx + 0.5);
      dx = dx - tx;
      
      vec3 g000 = vec3(dx.x,dy.x,dz.x);
      vec3 g100 = vec3(dx.y,dy.y,dz.y);
      vec3 g010 = vec3(dx.z,dy.z,dz.z);
      vec3 g110 = vec3(dx.w,dy.w,dz.w);
      vec3 g001 = vec3(dw.x,Ox.y-0.5,Oy.y-0.5);
      vec3 g101 = vec3(dw.y,Oz.y-0.5,Ow.y-0.5);
      vec3 g011 = vec3(dw.z,Ox.z-0.5,Oy.z-0.5);
      vec3 g111 = vec3(dw.w,Oz.z-0.5,Ow.z-0.5);
      
      vec4 norm = taylorInvSqrt(vec4(dot(g000,g000), dot(g100,g100), dot(g010,g010), dot(g110,g110)));
      g000 *= norm.x;
      g100 *= norm.y;
      g010 *= norm.z;
      g110 *= norm.w;
      
      vec4 norm2 = taylorInvSqrt(vec4(dot(g001,g001), dot(g101,g101), dot(g011,g011), dot(g111,g111)));
      g001 *= norm2.x;
      g101 *= norm2.y;
      g011 *= norm2.z;
      g111 *= norm2.w;
      
      float n000 = dot(g000, Pf0);
      float n100 = dot(g100, vec3(Pf1.x, Pf0.yz));
      float n010 = dot(g010, vec3(Pf0.x, Pf1.y, Pf0.z));
      float n110 = dot(g110, vec3(Pf1.xy, Pf0.z));
      float n001 = dot(g001, vec3(Pf0.xy, Pf1.z));
      float n101 = dot(g101, vec3(Pf1.x, Pf0.y, Pf1.z));
      float n011 = dot(g011, vec3(Pf0.x, Pf1.yz));
      float n111 = dot(g111, Pf1);
      
      vec3 fade_xyz = fade(Pf0);
      float n_z00 = mix(n000, n100, fade_xyz.x);
      float n_z10 = mix(n010, n110, fade_xyz.x);
      float n_z01 = mix(n001, n101, fade_xyz.x);
      float n_z11 = mix(n011, n111, fade_xyz.x);
      
      float n_yz = mix(n_z00, n_z10, fade_xyz.y);
      float n_yz1 = mix(n_z01, n_z11, fade_xyz.y);
      
      return 2.2 * mix(n_yz, n_yz1, fade_xyz.z);
    }
    
    void main() {
      vNormal = normalize(normalMatrix * normal);
      // transform local position to world space
      vec4 worldPos = modelMatrix * vec4(position, 1.0);
      vPosition = worldPos.xyz;
      
      float noiseVal = 0.0;
      float speed = uTime * 2.0;
      
      if (uState < 0.5) {
        // IDLE - breathing noise
        noiseVal = noise(position * 2.5 + vec3(uTime * 0.6)) * 0.06;
      } else if (uState < 1.5) {
        // LISTENING - reactive noise
        noiseVal = noise(position * 3.5 + vec3(speed)) * (0.05 + uAmplitude * 0.4);
      } else if (uState < 2.5) {
        // THINKING - rapid vibration
        noiseVal = noise(position * 4.5 + vec3(uTime * 4.0)) * 0.08;
      } else if (uState < 3.5) {
        // EXECUTING - energetic bursts
        noiseVal = noise(position * 5.5 + vec3(speed * 2.0)) * 0.15;
      } else {
        // SPEAKING - rhythmic wave deformation
        float wave = sin(position.y * 12.0 + uTime * 8.0) * (0.05 + uAmplitude * 0.25);
        noiseVal = wave + noise(position * 3.0 + vec3(speed)) * 0.04;
      }
      
      vNoise = noiseVal;
      vec3 newPosition = position + normal * noiseVal;
      gl_Position = projectionMatrix * modelViewMatrix * vec4(newPosition, 1.0);
    }
  `,
  fragmentShader: `
    uniform vec3 uColor;
    uniform float uTime;
    uniform float uState;
    uniform float uAmplitude;
    
    varying vec3 vNormal;
    varying vec3 vPosition;
    varying float vNoise;
    
    void main() {
      // Glow calculation
      vec3 viewDir = normalize(cameraPosition - vPosition);
      float intensity = 1.0 - max(0.0, dot(vNormal, viewDir));
      
      float glowPower = 2.2;
      if (uState < 0.5) glowPower = 1.6;
      else if (uState < 1.5) glowPower = 1.5 - uAmplitude * 0.5;
      else if (uState < 2.5) glowPower = 1.8;
      else if (uState < 3.5) glowPower = 2.5;
      else glowPower = 1.7 - uAmplitude * 0.4;
      
      float glow = pow(intensity, glowPower);
      
      vec3 baseColor = uColor;
      
      // Dynamic colors per state
      if (uState < 0.5) {
        // IDLE - classic neon blue
        baseColor = vec3(0.0, 0.45, 1.0);
      } else if (uState < 1.5) {
        // LISTENING - neon cyan to mint green
        baseColor = mix(vec3(0.0, 0.8, 1.0), vec3(0.0, 1.0, 0.55), vNoise * 2.0 + 0.5);
      } else if (uState < 2.5) {
        // THINKING - royal purple to bright magenta
        baseColor = mix(vec3(0.48, 0.0, 1.0), vec3(1.0, 0.0, 0.5), sin(uTime + vPosition.x) * 0.5 + 0.5);
      } else if (uState < 3.5) {
        // EXECUTING - fiery red-orange to bright gold
        baseColor = mix(vec3(1.0, 0.25, 0.0), vec3(1.0, 0.85, 0.0), vNoise * 3.0 + 0.5);
      } else {
        // SPEAKING - deep teal to electric blue
        baseColor = mix(vec3(0.0, 0.55, 1.0), vec3(0.0, 1.0, 0.75), sin(uTime * 3.0) * 0.5 + 0.5);
      }
      
      vec3 finalColor = baseColor * (glow + 0.25);
      
      // Hologram transparent alpha blending
      float alpha = glow * 0.85 + 0.12;
      
      gl_FragColor = vec4(finalColor, alpha);
    }
  `
};

export default function BuddyOrb() {
  const meshRef = useRef();
  const materialRef = useRef();
  
  const assistantState = useAssistantStore((state) => state.assistantState);
  const amplitude = useAssistantStore((state) => state.amplitude);

  // Map assistantState string to float value for the shader
  const stateVal = useMemo(() => {
    switch (assistantState) {
      case 'LISTENING': return 1.0;
      case 'THINKING':
      case 'PROACTIVE_SUGGESTION':
        return 2.0;
      case 'EXECUTING': return 3.0;
      case 'SPEAKING':
      case 'STARTUP_GREETING':
        return 4.0;
      case 'CONVERSATION_MODE_STARTED':
      case 'CONVERSATION_MODE_ACTIVE':
        return 0.0;
      case 'IDLE':
      default: return 0.0;
    }
  }, [assistantState]);

  // Color mapping
  const baseColor = useMemo(() => {
    switch (assistantState) {
      case 'LISTENING': return new THREE.Color('#00e1ff');
      case 'THINKING': return new THREE.Color('#9400d3');
      case 'PROACTIVE_SUGGESTION': return new THREE.Color('#bb00ff');
      case 'EXECUTING': return new THREE.Color('#ff4500');
      case 'SPEAKING': return new THREE.Color('#00fa9a');
      case 'STARTUP_GREETING': return new THREE.Color('#ff00bb');
      case 'CONVERSATION_MODE_STARTED':
      case 'CONVERSATION_MODE_ACTIVE':
        return new THREE.Color('#ff0077');
      case 'IDLE':
      default: return new THREE.Color('#0055ff');
    }
  }, [assistantState]);

  // Smooth uniform interpolation to prevent jerky changes
  useFrame((state) => {
    if (!materialRef.current) return;
    
    const time = state.clock.getElapsedTime();
    materialRef.current.uniforms.uTime.value = time;
    
    // Smooth amplitude value
    const targetAmp = amplitude;
    materialRef.current.uniforms.uAmplitude.value += (targetAmp - materialRef.current.uniforms.uAmplitude.value) * 0.25;
    
    // Smooth state change uniform
    materialRef.current.uniforms.uState.value += (stateVal - materialRef.current.uniforms.uState.value) * 0.15;
    
    // Smooth color change uniform
    materialRef.current.uniforms.uColor.value.lerp(baseColor, 0.1);

    // Dynamic rotation of the mesh
    if (meshRef.current) {
      let speedMult = 0.35;
      if (assistantState === 'THINKING') speedMult = 1.2;
      if (assistantState === 'EXECUTING') speedMult = 2.2;
      
      meshRef.current.rotation.y = time * speedMult;
      meshRef.current.rotation.x = time * speedMult * 0.3;
      
      // Floating/breathing movement on y-axis
      const floatRange = assistantState === 'EXECUTING' ? 0.18 : 0.08;
      const floatFreq = assistantState === 'EXECUTING' ? 6 : 2;
      meshRef.current.position.y = Math.sin(time * floatFreq) * floatRange;
      
      // Scale pulsing
      let baseScale = 1.0;
      if (assistantState === 'LISTENING') {
        baseScale = 1.0 + amplitude * 0.4;
      } else if (assistantState === 'EXECUTING') {
        // Intense heartbeat scale pulsing
        baseScale = 1.0 + Math.abs(Math.sin(time * 12)) * 0.18;
      } else if (assistantState === 'SPEAKING' || assistantState === 'STARTUP_GREETING') {
        const activeAmp = amplitude > 0 ? amplitude : (0.08 + 0.08 * Math.abs(Math.sin(time * 7.0)));
        baseScale = 1.0 + activeAmp * 0.3;
      } else {
        // Slow breathing scale
        baseScale = 1.0 + Math.sin(time * 2.0) * 0.03;
      }
      
      // Lerp scale
      meshRef.current.scale.lerp(new THREE.Vector3(baseScale, baseScale, baseScale), 0.2);
    }
  });

  return (
    <mesh ref={meshRef}>
      <sphereGeometry args={[1.0, 128, 128]} />
      <shaderMaterial
        ref={materialRef}
        vertexShader={BuddyShader.vertexShader}
        fragmentShader={BuddyShader.fragmentShader}
        uniforms={useMemo(() => THREE.UniformsUtils.clone(BuddyShader.uniforms), [])}
        transparent={true}
        blending={THREE.NormalBlending}
        depthWrite={true}
      />
    </mesh>
  );
}
