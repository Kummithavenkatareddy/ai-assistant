import { create } from 'zustand';

export const useAssistantStore = create((set) => ({
  assistantState: 'IDLE', // 'IDLE' | 'LISTENING' | 'THINKING' | 'EXECUTING' | 'SPEAKING'
  amplitude: 0.0,
  currentAction: '',
  currentCommand: '',
  connectionStatus: 'DISCONNECTED',
  
  setAssistantState: (state) => set({ assistantState: state }),
  setAmplitude: (amp) => set({ amplitude: amp }),
  setCurrentAction: (action) => set({ currentAction: action }),
  setCurrentCommand: (command) => set({ currentCommand: command }),
  setConnectionStatus: (status) => set({ connectionStatus: status }),
}));
