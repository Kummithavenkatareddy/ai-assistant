import { Canvas } from '@react-three/fiber';
import { OrbitControls } from '@react-three/drei';
import { EffectComposer, Bloom } from '@react-three/postprocessing';
import BuddyOrb from './BuddyOrb';
import WaveRings from './WaveRings';
import EnergyRings from './EnergyRings';
import Particles from './Particles';

export default function OrbScene() {
  return (
    <div style={{ width: '100vw', height: '100vh', position: 'absolute', top: 0, left: 0, zIndex: 1 }}>
      <Canvas
        camera={{ position: [0, 0, 4.5], fov: 60 }}
        gl={{ antialias: true, alpha: false }}
      >
        <color attach="background" args={['#070a13']} />
        
        {/* Lights */}
        <ambientLight intensity={0.4} />
        <pointLight position={[5, 5, 5]} intensity={1.5} />
        <pointLight position={[-5, -5, -5]} intensity={0.5} />

        {/* Scene Components */}
        <BuddyOrb />
        <WaveRings />
        <EnergyRings />
        <Particles />

        {/* Orbit Controls with smooth damping */}
        <OrbitControls
          enableDamping={true}
          dampingFactor={0.05}
          maxDistance={8}
          minDistance={2}
          enablePan={false}
          enableZoom={true}
        />

        {/* Postprocessing Bloom for glowing neon energy */}
        <EffectComposer>
          <Bloom
            intensity={1.5}
            luminanceThreshold={0.1}
            luminanceSmoothing={0.9}
            mipmapBlur={true}
          />
        </EffectComposer>
      </Canvas>
    </div>
  );
}
