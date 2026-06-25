import { create } from 'zustand';

export const useAssistantStore = create((set) => ({
  assistantState: 'IDLE', 
  amplitude: 0.0,
  currentAction: '',
  currentCommand: '',
  connectionStatus: 'DISCONNECTED',
  chatHistory: [],
  
  // Working Memory & Project Awareness States
  memories: [],
  sessionSummaries: [],
  activeProject: 'global',
  projects: [],
  projectTasks: [],
  
  // Neural Vision States
  visionActive: false,
  latestScreenshot: null,
  latestAnalysis: null,
  visionProvider: 'gemini',
  
  setAssistantState: (state) => set({ assistantState: state }),
  setAmplitude: (amp) => set({ amplitude: amp }),
  setCurrentAction: (action) => set({ currentAction: action }),
  setCurrentCommand: (command) => set({ currentCommand: command }),
  setConnectionStatus: (status) => set({ connectionStatus: status }),
  addChatMessage: (sender, text) => set((state) => ({
    chatHistory: [...state.chatHistory, { sender, text }].slice(-50)
  })),
  
  setMemories: (memories) => set({ memories }),
  setSessionSummaries: (summaries) => set({ sessionSummaries: summaries }),
  setActiveProject: (proj) => set({ activeProject: proj }),
  setProjects: (projects) => set({ projects }),
  setProjectTasks: (tasks) => set({ projectTasks: tasks }),
  
  setVisionActive: (active) => set({ visionActive: active }),
  setLatestScreenshot: (scr) => set({ latestScreenshot: scr }),
  setLatestAnalysis: (analysis) => set({ latestAnalysis: analysis }),
  setVisionProvider: (provider) => set({ visionProvider: provider }),
}));
