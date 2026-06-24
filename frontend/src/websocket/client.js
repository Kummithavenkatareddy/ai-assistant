import { useAssistantStore } from '../state/useAssistantStore';

let socket = null;
let reconnectTimeout = null;
let mockInterval = null;
let mockAmplitudeInterval = null;

const STATES = ['IDLE', 'LISTENING', 'THINKING', 'EXECUTING', 'SPEAKING'];
const ACTIONS = ['open_chrome', 'whatsapp_send', 'search_weather', 'terminal_run'];
const COMMANDS = ['Open Google Chrome', 'Send WhatsApp message to Mom', 'Search weather in New York', 'Run main.py in terminal'];

function startMockSimulator() {
  if (mockInterval) return;
  console.log('[WebSocket] Starting mock simulator fallback...');
  
  const store = useAssistantStore.getState();
  let stateIndex = 0;
  
  // Set initial state
  store.setAssistantState('IDLE');
  
  mockInterval = setInterval(() => {
    stateIndex = (stateIndex + 1) % STATES.length;
    const nextState = STATES[stateIndex];
    
    store.setAssistantState(nextState);
    console.log(`[Mock Assistant] State changed to: ${nextState}`);
    
    if (nextState === 'EXECUTING') {
      const randomIdx = Math.floor(Math.random() * ACTIONS.length);
      store.setCurrentAction(ACTIONS[randomIdx]);
      store.setCurrentCommand(COMMANDS[randomIdx]);
    } else if (nextState === 'LISTENING') {
      store.setCurrentCommand('Listening for command...');
      store.setCurrentAction('');
    } else if (nextState === 'THINKING') {
      store.setCurrentCommand('Thinking (Gemini Planner)...');
      store.setCurrentAction('');
    } else if (nextState === 'SPEAKING') {
      store.setCurrentCommand('Buddy is speaking...');
      store.setCurrentAction('');
    } else {
      store.setCurrentAction('');
      store.setCurrentCommand('');
    }
  }, 6000); // Cycle state every 6 seconds

  // Amplitude simulator for LISTENING and SPEAKING
  mockAmplitudeInterval = setInterval(() => {
    const currentState = useAssistantStore.getState().assistantState;
    if (currentState === 'LISTENING' || currentState === 'SPEAKING') {
      // Clean undulating wave pattern for sound simulation
      const base = currentState === 'LISTENING' ? 0.3 : 0.2;
      const range = currentState === 'LISTENING' ? 0.5 : 0.6;
      const amp = base + range * Math.abs(Math.sin(Date.now() * 0.005)) + (Math.random() - 0.5) * 0.1;
      store.setAmplitude(Math.max(0.01, Math.min(1.0, amp)));
    } else {
      store.setAmplitude(0.0);
    }
  }, 100);
}

function stopMockSimulator() {
  if (mockInterval) {
    clearInterval(mockInterval);
    mockInterval = null;
  }
  if (mockAmplitudeInterval) {
    clearInterval(mockAmplitudeInterval);
    mockAmplitudeInterval = null;
  }
}

export function sendWebSocketEvent(event, data = {}) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    const payload = JSON.stringify({ event, data });
    socket.send(payload);
    console.log('[WebSocket] Sent event to backend:', payload);
    return true;
  } else {
    console.warn('[WebSocket] Cannot send event, socket is not open.', { event, data });
    return false;
  }
}

export function connectWebSocket() {
  const store = useAssistantStore.getState();
  
  if (socket) {
    socket.close();
  }

  store.setConnectionStatus('CONNECTING');
  console.log('[WebSocket] Connecting to ws://localhost:8000/ws...');

  try {
    socket = new WebSocket('ws://localhost:8000/ws');

    socket.onopen = () => {
      console.log('[WebSocket] Connected to backend Python assistant.');
      store.setConnectionStatus('CONNECTED');
      stopMockSimulator();
      if (reconnectTimeout) {
        clearTimeout(reconnectTimeout);
        reconnectTimeout = null;
      }
    };

    socket.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        console.log('[WebSocket] Message received:', data);
        
        const state = data.state;
        const amplitude = data.amplitude !== undefined ? data.amplitude : (data.data && data.data.amplitude);
        const action = data.action !== undefined ? data.action : (data.data && data.data.action);
        const command = data.command !== undefined ? data.command : (data.data && (data.data.text || data.data.command));

        if (state) {
          store.setAssistantState(state);
          
          if (state === 'LISTENING' && data.data && data.data.status === 'recording') {
            store.setCurrentCommand('Listening...');
            store.setCurrentAction('');
          } else if (state === 'THINKING' && data.data && data.data.source) {
            store.setCurrentCommand(`Thinking (${data.data.source})...`);
          } else if (state === 'THINKING' && command) {
            store.setCurrentCommand(command);
          } else if (state === 'SPEAKING' && command) {
            store.setCurrentCommand(command);
          } else if (state === 'IDLE') {
            store.setCurrentCommand('');
            store.setCurrentAction('');
          }
        }
        
        if (amplitude !== undefined && amplitude !== null) {
          store.setAmplitude(amplitude);
        }
        if (action !== undefined && action !== null) {
          store.setCurrentAction(action);
        }
        if (command !== undefined && command !== null && state !== 'THINKING' && state !== 'SPEAKING') {
          store.setCurrentCommand(command);
        }
      } catch (err) {
        console.error('[WebSocket] Error parsing event data:', err);
      }
    };


    socket.onerror = (error) => {
      console.error('[WebSocket] Error:', error);
    };

    socket.onclose = (event) => {
      console.log('[WebSocket] Disconnected. Reconnecting in 5 seconds...');
      store.setConnectionStatus('DISCONNECTED');
      
      // Start mock simulation when connection fails or closes
      startMockSimulator();

      // Reconnect attempt in 5 seconds
      if (!reconnectTimeout) {
        reconnectTimeout = setTimeout(() => {
          reconnectTimeout = null;
          connectWebSocket();
        }, 5000);
      }
    };
  } catch (err) {
    console.error('[WebSocket] Failed to instantiate WebSocket:', err);
    store.setConnectionStatus('DISCONNECTED');
    startMockSimulator();
  }
}
