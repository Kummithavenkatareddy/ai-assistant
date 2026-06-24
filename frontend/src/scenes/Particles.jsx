import { useRef, useMemo } from 'react';
import { useFrame } from '@react-three/fiber';
import * as THREE from 'three';
import { useAssistantStore } from '../state/useAssistantStore';

export default function Particles() {
  const pointsRef = useRef();
  const assistantState = useAssistantStore((state) => state.assistantState);
  const amplitude = useAssistantStore((state) => state.amplitude);

  // Generate particle positions
  const count = 500;
  const [positions, speeds] = useMemo(() => {
    const pos = new Float32Array(count * 3);
    const spd = new Float32Array(count);
    for (let i = 0; i < count; i++) {
      // Random coordinates in a sphere shell
      const r = 2.5 + Math.random() * 3.0; // Distance from center
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(2 * Math.random() - 1);
      
      pos[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      pos[i * 3 + 1] = r * Math.sin(phi) * Math.sin(theta);
      pos[i * 3 + 2] = r * Math.cos(phi);
      
      spd[i] = 0.2 + Math.random() * 0.8;
    }
    return [pos, spd];
  }, []);

  useFrame((state) => {
    if (!pointsRef.current) return;
    
    const time = state.clock.getElapsedTime();
    
    // Rotate particle field based on state
    let speedMult = 0.05;
    if (assistantState === 'THINKING') {
      speedMult = 0.25; // Spin quickly in thinking mode
    } else if (assistantState === 'EXECUTING') {
      speedMult = 0.6;  // Extreme speed on execute
    } else if (assistantState === 'LISTENING') {
      speedMult = 0.08 + amplitude * 0.2; // Pulse rotation with audio
    } else if (assistantState === 'SPEAKING') {
      speedMult = 0.12;
    }
    
    pointsRef.current.rotation.y = time * speedMult;
    pointsRef.current.rotation.x = time * speedMult * 0.5;
  });

  // Decide particle color based on state
  const color = useMemo(() => {
    switch (assistantState) {
      case 'LISTENING':
        return new THREE.Color('#00ffbb');
      case 'THINKING':
        return new THREE.Color('#bb00ff');
      case 'EXECUTING':
        return new THREE.Color('#ff5500');
      case 'SPEAKING':
        return new THREE.Color('#00aaff');
      case 'IDLE':
      default:
        return new THREE.Color('#0088cc');
    }
  }, [assistantState]);

  return (
    <points ref={pointsRef}>
      <bufferGeometry>
        <bufferAttribute
          attach="attributes-position"
          args={[positions, 3]}
        />
      </bufferGeometry>
      <pointsMaterial
        color={color}
        size={0.06}
        sizeAttenuation={true}
        transparent={true}
        opacity={assistantState === 'IDLE' ? 0.35 : 0.75}
        depthWrite={false}
        blending={THREE.AdditiveBlending}
      />
    </points>
  );
}
