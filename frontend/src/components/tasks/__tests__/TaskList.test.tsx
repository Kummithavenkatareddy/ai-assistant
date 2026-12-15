import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, vi } from 'vitest';
import { TaskList } from '../TaskList';
import { fetchTasks } from '../../../services/api';

vi.mock('../../../services/api', () => ({ fetchTasks: vi.fn(), cancelTask: vi.fn() }));
// @ts-ignore React test environment marker
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

it('keeps the newer backend snapshot when an older request finishes late', async () => {
  let resolveOld!: (value: any) => void;
  let resolveNew!: (value: any) => void;
  vi.mocked(fetchTasks)
    .mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }))
    .mockImplementationOnce(() => new Promise(resolve => { resolveNew = resolve; }));
  const container = document.createElement('div');
  const root = createRoot(container);
  const task = (goal: string) => ({ task_id: 'task', goal, status: 'RUNNING',
    created_at: Date.now() / 1000, updated_at: Date.now() / 1000, priority: 'NORMAL' });
  try {
    await act(async () => root.render(<TaskList onSelectTask={() => {}} refreshTrigger={0} />));
    await act(async () => root.render(<TaskList onSelectTask={() => {}} refreshTrigger={1} />));
    await act(async () => resolveNew({ tasks: [task('Current backend state')] }));
    await act(async () => resolveOld({ tasks: [task('Stale backend state')] }));
    expect(container.textContent).toContain('Current backend state');
    expect(container.textContent).not.toContain('Stale backend state');
  } finally {
    await act(async () => root.unmount());
  }
});

it('displays sanitized browser milestone, paused reason, and verified result', async () => {
  vi.mocked(fetchTasks).mockResolvedValueOnce({
    tasks: [
      {
        task_id: 'btask_ui_1',
        session_id: 'default_session',
        goal: 'Search trains to Chennai',
        status: 'WAITING_FOR_USER',
        created_at: Date.now() / 1000,
        updated_at: Date.now() / 1000,
        browser_progress: {
          current_milestone: 'SELECT_OPTION',
          paused_reason: 'Manual sign-in required before confirmation',
          verified_summary: 'Verified 2 search filters applied',
        },
      },
    ],
    total: 1,
  });
  const container = document.createElement('div');
  const root = createRoot(container);
  try {
    await act(async () => root.render(<TaskList onSelectTask={() => {}} refreshTrigger={0} />));
    expect(container.textContent).toContain('Milestone: SELECT_OPTION');
    expect(container.textContent).toContain('Paused: Manual sign-in required before confirmation');
    expect(container.textContent).toContain('Verified 2 search filters applied');
  } finally {
    await act(async () => root.unmount());
  }
});
