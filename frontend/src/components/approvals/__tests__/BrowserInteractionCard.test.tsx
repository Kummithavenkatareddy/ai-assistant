import { describe, it, expect, vi, afterEach } from 'vitest';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserInteractionCard, BrowserPendingInteraction } from '../BrowserInteractionCard';

describe('BrowserInteractionCard', () => {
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
  });

  function renderCard(interaction: BrowserPendingInteraction, onResolve = vi.fn()) {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root!.render(<BrowserInteractionCard interaction={interaction} onResolve={onResolve} />);
    });
    return { container, onResolve };
  }

  it('renders profile selection candidates and remembers preference when resolved', () => {
    const { container, onResolve } = renderCard({
      interaction_id: 'pi_prof_1',
      task_id: 'btask_prof_1',
      question_type: 'PROFILE_SELECTION',
      question: 'Multiple browser profiles are available. Choose one to continue.',
      candidates: [
        { profile_id: 'sam_work', display_name: 'Work Profile' },
        { profile_id: 'sam_personal', display_name: 'Personal Profile' },
      ],
    });

    expect(container.textContent).toContain('Select Browser Automation Profile');
    const secondBtn = Array.from(container.querySelectorAll('button')).find(
      (b) => b.textContent?.includes('Personal Profile')
    );
    expect(secondBtn).toBeTruthy();

    act(() => {
      secondBtn!.click();
    });

    const submitBtn = Array.from(container.querySelectorAll('button')).find(
      (b) => b.textContent?.includes('Use Selected Profile')
    );
    expect(submitBtn).toBeTruthy();

    act(() => {
      submitBtn!.click();
    });

    expect(onResolve).toHaveBeenCalledWith({
      interaction_id: 'pi_prof_1',
      task_id: 'btask_prof_1',
      profile_id: 'sam_personal',
      remember_preference: true,
      user_response: 'sam_personal',
    });
  });

  it('renders manual browser resume controls for auth/CAPTCHA pauses', () => {
    const { container, onResolve } = renderCard({
      interaction_id: 'pi_auth_1',
      task_id: 'btask_auth_1',
      question_type: 'CONFIRMATION',
      question: 'Please sign in on the open page and resume when finished.',
    });

    expect(container.textContent).toContain('Browser Action Required');
    const resumeBtn = Array.from(container.querySelectorAll('button')).find(
      (b) => b.textContent?.includes('Completed & Resume')
    );
    expect(resumeBtn).toBeTruthy();

    act(() => {
      resumeBtn!.click();
    });

    expect(onResolve).toHaveBeenCalledWith({
      interaction_id: 'pi_auth_1',
      task_id: 'btask_auth_1',
      user_response: 'Done',
    });
  });
});
