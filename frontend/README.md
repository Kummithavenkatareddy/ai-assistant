# Buddy AI Assistant Visualizer

A real-time 3D AI assistant visualization interface for Buddy, built with React, Three.js, React Three Fiber, Drei, and Zustand.

## Core Features

- **Floating 3D Orb Brain**: Central floating mesh running custom vertex displacement shaders and dynamic glow colors for states.
- **Audio-Reactive (VAD)**: Pulsates in scale, glow, and rings dynamically synchronized with VAD audio amplitude.
- **State-Aware Shaders**:
  - `IDLE`: Calm breathing animation with cool blue emissive glow.
  - `LISTENING`: Expanding radial waves and glowing cyan/mint deformation synced to input volume.
  - `THINKING`: Rapid violet/magenta segmented energy rings spinning on multiple axes.
  - `EXECUTING`: High-frequency orange/gold spike bursts and scale pulses.
  - `SPEAKING`: Smooth undulating sine deformation and teal/blue wave ripple scaling.
- **Sci-Fi Glassmorphic HUD**: Futuristic overlay indicating state, current transcribed command, executing terminal actions, connection badges, and dynamic volume bars.
- **WebSocket connection & Mock Simulator Fallback**: Auto-connects to backend websocket stream `ws://localhost:8000/ws`. If the python backend is offline, it automatically starts a gorgeous mock visual simulator loop (custom VAD state transitions and undulating amplitude curves) to keep the visualizer alive.
- **Manual Simulator Console**: Toggleable override panel allowing you to manually trigger states, mock commands, inject actions, and slide audio amplitude levels.

## Run Instructions

To install and start the frontend application:

1. Navigate to the `frontend` directory:
   ```bash
   cd frontend
   ```
2. Install npm dependencies:
   ```bash
   npm install
   ```
3. Start the Vite local development server:
   ```bash
   npm run dev
   ```
4. Open the displayed URL (typically `http://localhost:5173`) in your browser.
5. Click **"Console"** in the top right to test the different 3D shader and particle animations using the Simulator Override panel!
