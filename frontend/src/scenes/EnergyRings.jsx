import { useRef } from 'react';
import { useFrame } from '@react-three/fiber';
import * as THREE from 'three';
import { useAssistantStore } from '../state/useAssistantStore';

export default function EnergyRings() {
  const ringsRef = useRef();
  const assistantState = useAssistantStore((state) => state.assistantState);

  useFrame((state) => {
    if (!ringsRef.current || assistantState !== 'THINKING') return;
    const time = state.clock.getElapsedTime();

    // Rotate individual segmented rings in opposite directions
    const ring1 = ringsRef.current.children[0];
    const ring2 = ringsRef.current.children[1];
    const ring3 = ringsRef.current.children[2];

    if (ring1) {
      ring1.rotation.z = time * 1.5;
      ring1.rotation.y = time * 0.5;
    }
    if (ring2) {
      ring2.rotation.z = -time * 1.2;
      ring2.rotation.x = time * 0.4;
    }
    if (ring3) {
      ring3.rotation.y = -time * 1.0;
      ring3.rotation.x = -time * 0.3;
    }
  });

  if (assistantState !== 'THINKING') return null;

  return (
    <group ref={ringsRef}>
      {/* Ring 1 - XY alignment */}
      <mesh>
        <torusGeometry args={[1.4, 0.02, 16, 100]} />
        <meshBasicMaterial
          color="#bb00ff"
          transparent={true}
          opacity={0.8}
          blending={THREE.AdditiveBlending}
          depthWrite={false}
        />
      </mesh>
      
      {/* Ring 2 - Slightly tilted */}
      <mesh rotation={[Math.PI / 4, Math.PI / 4, 0]}>
        <torusGeometry args={[1.5, 0.015, 16, 100]} />
        <meshBasicMaterial
          color="#ff00bb"
          transparent={true}
          opacity={0.6}
          blending={THREE.AdditiveBlending}
          depthWrite={false}
        />
      </mesh>
      
      {/* Ring 3 - Horizontal/tilt */}
      <mesh rotation={[Math.PI / 2, 0, Math.PI / 6]}>
        <torusGeometry args={[1.6, 0.025, 16, 100]} />
        <meshBasicMaterial
          color="#8800ff"
          transparent={true}
          opacity={0.5}
          blending={THREE.AdditiveBlending}
          depthWrite={false}
        />
      </mesh>
    </group>
  );
}
