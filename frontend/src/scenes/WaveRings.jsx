import { useRef, useMemo } from 'react';
import { useFrame } from '@react-three/fiber';
import * as THREE from 'three';
import { useAssistantStore } from '../state/useAssistantStore';

export default function WaveRings() {
  const ringRef = useRef();
  const assistantState = useAssistantStore((state) => state.assistantState);
  const amplitude = useAssistantStore((state) => state.amplitude);

  // Maintain list of 3 wave rings with different offsets
  const rings = useMemo(() => [
    { id: 1, delay: 0.0 },
    { id: 2, delay: 0.33 },
    { id: 3, delay: 0.66 }
  ], []);

  useFrame((state) => {
    if (!ringRef.current || assistantState !== 'LISTENING') return;
    const time = state.clock.getElapsedTime();
    
    // Scale and fade out each ring
    ringRef.current.children.forEach((child, index) => {
      const config = rings[index];
      // Progress calculation between 0 and 1
      let progress = ((time * 0.8) + config.delay) % 1.0;
      
      // Scale from 1.2 to 3.5
      const scale = 1.2 + progress * 2.3;
      child.scale.set(scale, scale, 1);
      
      // Fade out based on progress
      const opacity = (1.0 - progress) * (0.2 + amplitude * 0.8);
      child.material.opacity = opacity;
    });
  });

  if (assistantState !== 'LISTENING') return null;

  return (
    <group ref={ringRef} rotation={[-Math.PI / 2, 0, 0]}>
      {rings.map((ring) => (
        <mesh key={ring.id}>
          <ringGeometry args={[1.0, 1.02, 64]} />
          <meshBasicMaterial
            color="#00ffcc"
            transparent={true}
            opacity={0.0}
            side={THREE.DoubleSide}
            blending={THREE.AdditiveBlending}
            depthWrite={false}
          />
        </mesh>
      ))}
    </group>
  );
}
