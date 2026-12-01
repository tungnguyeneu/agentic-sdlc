import { ApprovalOut } from '../app/api/models';

export function approval(extra: Partial<ApprovalOut> = {}): ApprovalOut {
  return {
    id: 4,
    run_id: 2,
    stage: 'pr',
    kind: 'pre_pr',
    status: 'pending',
    summary: 'Ready for PR: Farewell',
    options: ['approve', 'request_changes', 'abort'],
    allowed_reentry: { request_changes: ['plan', 'tests', 'implement'] },
    artifacts: [],
    checkpoint_sha: 'a'.repeat(40),
    suggested_reentry: 'implement',
    question: null,
    choices: [],
    requested_at: '2026-12-01T10:00:00Z',
    expires_at: '2026-12-02T10:00:00Z',
    decided_by: null,
    decided_at: null,
    decision: null,
    comment: null,
    reentry_stage: null,
    inline_comments: [],
    plan: null,
    answer: null,
    ...extra,
  };
}
