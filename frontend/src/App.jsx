import { useEffect } from 'react';
import OrbScene from './scenes/OrbScene';
import HUD from './components/HUD';
import { connectWebSocket } from './websocket/client';
import './App.css';

export default function App() {
  useEffect(() => {
    // Start WebSocket connection to python backend
    connectWebSocket();
  }, []);

  return (
    <div className="app-container">
      {/* 3D Visualizer Scene */}
      <OrbScene />
      
      {/* 2D HUD Controls Overlay */}
      <HUD />
    </div>
  );
}
