import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, vi } from 'vitest';
import { ApprovalCard } from '../ApprovalCard';
import { PendingApproval } from '../../../types/approvals';

vi.mock('../../../services/api', () => ({
  fetchFileDiff: vi.fn().mockRejectedValue(new Error('not used')),
}));

// @ts-ignore React test environment marker
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

function makeApproval(overrides: Partial<PendingApproval> = {}): PendingApproval {
  return {
    approval_id: 'appr-test-123456',
    confirmation_id: 'conf-1',
    task_id: 'task_parent_1:v1:step_1',
    parent_task_id: 'task_parent_1',
    step_id: 'step_1',
    plan_id: 'plan_task_parent_1_v1',
    plan_version: '1',
    session_id: 'sess_1',
    tool_name: 'files.delete',
    operation: 'delete',
    arguments: { path: '/tmp/secret.txt', recursive: false },
    canonical_resource_id: '/tmp/secret.txt',
    human_preview_text: 'Delete /tmp/secret.txt',
    risk_level: 'CONFIRMATION_REQUIRED',
    status: 'PENDING',
    created_at_utc: '2026-11-25T00:00:00Z',
    expires_at_utc: '2026-11-25T00:05:00Z',
    ...overrides,
  };
}

describe('ApprovalCard lifecycle presentation', () => {
  it('renders bound task/step/resource context without exposing secrets or capabilities', async () => {
    const container = document.createElement('div');
    const root = createRoot(container);
    const onResolve = vi.fn();
    try {
      await act(async () =>
        root.render(<ApprovalCard approval={makeApproval()} onResolve={onResolve} />)
      );
      const text = container.textContent || '';
      expect(text).toContain('Task: task_parent_1');
      expect(text).toContain('Step: step_1');
      expect(text).toContain('Plan v1');
      expect(text).toContain('Resource: /tmp/secret.txt');
      expect(text).not.toContain('HMAC');
      expect(text).not.toContain('signature');

      const buttons = Array.from(container.querySelectorAll('button'));
      const approveBtn = buttons.find((b) => b.textContent?.includes('Authorize & Proceed'));
      expect(approveBtn?.disabled).toBe(false);
    } finally {
      await act(async () => root.unmount());
    }
  });

  it('disables decision buttons cleanly while submitted and reflects approved/expired/rejected states', async () => {
    const container = document.createElement('div');
    const root = createRoot(container);
    const onResolve = vi.fn();
    try {
      await act(async () =>
        root.render(
          <ApprovalCard
            approval={makeApproval({ status: 'SUBMITTED', resolvingDecision: 'APPROVED' })}
            onResolve={onResolve}
          />
        )
      );
      expect(container.textContent).toContain('Submitting approved');
      expect(container.textContent).toContain('Authorizing...');
      const disabledBtns = Array.from(container.querySelectorAll('button')).filter(
        (b) => b.textContent?.includes('Denying') || b.textContent?.includes('Authorizing') || b.textContent?.includes('Deny')
      );
      expect(disabledBtns.every((b) => b.disabled)).toBe(true);

      await act(async () =>
        root.render(<ApprovalCard approval={makeApproval({ status: 'EXPIRED' })} onResolve={onResolve} />)
      );
      expect(container.textContent).toContain('Approval expired before resolution.');

      await act(async () =>
        root.render(<ApprovalCard approval={makeApproval({ status: 'APPROVED' })} onResolve={onResolve} />)
      );
      expect(container.textContent).toContain('Approved — resuming execution.');
    } finally {
      await act(async () => root.unmount());
    }
  });
});
