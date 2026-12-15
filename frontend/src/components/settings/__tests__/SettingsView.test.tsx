import { describe, it, expect, vi, afterEach } from 'vitest';
import { act } from 'react';
import { createRoot } from 'react-dom/client';

vi.mock('../../../services/api', () => ({
  fetchSettings: vi.fn().mockResolvedValue({ settings: { voice_provider: 'local', llm_provider: 'gemini' } }),
  updateSettings: vi.fn().mockResolvedValue({ settings: { voice_provider: 'local', llm_provider: 'gemini' } }),
  fetchMicrophoneStatus: vi.fn().mockResolvedValue({ device_name: 'Default Mic' }),
  fetchBrowserPreferences: vi.fn().mockResolvedValue({
    profiles: [{ profile_id: 'sam_default', display_name: 'SAM Default', user_data_dir: 'x', kind: 'managed', is_default: true, last_used_at: 0 }],
    preferred_profile_id: 'sam_default',
    browser_visibility: 'visible',
    execution_visualization: {
      show_virtual_cursor: true,
      highlight_active_elements: true,
      show_action_descriptions: true,
      performance_mode: false,
    },
  }),
  updateBrowserPreferences: vi.fn().mockImplementation(async (payload: any) => ({
    profiles: [],
    preferred_profile_id: 'sam_default',
    browser_visibility: 'visible',
    execution_visualization: {
      show_virtual_cursor: true,
      highlight_active_elements: true,
      show_action_descriptions: true,
      performance_mode: false,
      ...(payload?.execution_visualization || {}),
    },
  })),
}));

vi.mock('../../../services/audio/AudioInputManager', () => ({
  audioInputManager: {
    getSelectedDeviceId: () => '',
    getState: () => 'IDLE',
    getError: () => null,
    getCaptureDiagnostics: () => ({ selectionPolicy: 'auto', isVirtualDevice: false, explicitSelection: false, trackReadyState: 'live', captureGeneration: 1 }),
    getSignalDiagnostics: () => ({ pcmRms: 0, pcmPeak: 0 }),
    enumerateDevices: async () => [],
    subscribeState: () => () => {},
    subscribeTelemetry: () => () => {},
    selectDevice: async () => {},
    requestPermission: async () => {},
    startListening: async () => {},
  },
  isBrowserAudioDeviceAlias: () => false,
  isVirtualAudioDeviceLabel: () => false,
}));

import { SettingsView } from '../SettingsView';
import * as api from '../../../services/api';

describe('SettingsView Execution Visualization', () => {
  let container: HTMLDivElement | null = null;
  let root: ReturnType<typeof createRoot> | null = null;

  afterEach(() => {
    if (root) {
      act(() => {
        root!.unmount();
      });
    }
    if (container && container.parentNode) {
      container.parentNode.removeChild(container);
    }
    container = null;
    root = null;
    vi.clearAllMocks();
  });

  it('renders Execution Visualization toggles and persists immediate updates', async () => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);

    await act(async () => {
      root!.render(<SettingsView />);
    });
    await act(async () => {
      await Promise.resolve();
    });

    const cursorBox = container.querySelector('input[aria-label="Show SAM virtual cursor"]') as HTMLInputElement;
    const highlightBox = container.querySelector('input[aria-label="Highlight active elements"]') as HTMLInputElement;
    const descBox = container.querySelector('input[aria-label="Show action descriptions"]') as HTMLInputElement;
    const perfBox = container.querySelector('input[aria-label="Performance mode — visualization disabled"]') as HTMLInputElement;

    expect(cursorBox?.checked).toBe(true);
    expect(highlightBox?.checked).toBe(true);
    expect(descBox?.checked).toBe(true);
    expect(perfBox?.checked).toBe(false);

    await act(async () => {
      perfBox.click();
      await Promise.resolve();
    });

    expect(api.updateBrowserPreferences).toHaveBeenCalledWith({
      execution_visualization: {
        show_virtual_cursor: true,
        highlight_active_elements: true,
        show_action_descriptions: true,
        performance_mode: true,
      },
    });
  });
});
