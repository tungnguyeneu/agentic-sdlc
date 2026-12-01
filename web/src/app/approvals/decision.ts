import { ApprovalOut, Decision, DecisionIn, InlineCommentIn, Stage } from '../api/models';

export class DecisionError extends Error {}

export interface DecisionForm {
  comment: string;
  reentry: Stage | null;
  answer: string;
  plan: unknown;
}

const REENTRY: readonly Decision[] = ['request_changes', 'retry', 'resume'];
const WITH_COMMENTS: readonly Decision[] = ['request_changes', 'retry'];

export const OPTION_LABELS: Record<Decision, string> = {
  approve: 'Approve',
  edit: 'Save as edit',
  request_changes: 'Request changes',
  reject: 'Reject',
  abort: 'Abort run',
  answer: 'Send answer',
  retry: 'Retry',
  fix_by_hand: 'Fix by hand',
  resume: 'Resume',
};

export function needsReentry(option: Decision): boolean {
  return REENTRY.includes(option);
}

export function reentryChoices(approval: ApprovalOut, option: Decision): Stage[] {
  return approval.allowed_reentry[option] ?? [];
}

/** The decision body the API expects; throws DecisionError when the form misses what the option needs. */
export function buildDecision(
  approval: ApprovalOut,
  option: Decision,
  form: DecisionForm,
  comments: InlineCommentIn[],
): DecisionIn {
  if (!approval.options.includes(option)) {
    throw new DecisionError(`${option} is not offered`);
  }
  const body: DecisionIn = { decision: option, comment: form.comment.trim() };
  if (needsReentry(option)) {
    const stage = form.reentry ?? approval.suggested_reentry;
    if (stage === null) {
      throw new DecisionError('choose a re-entry stage');
    }
    if (!reentryChoices(approval, option).includes(stage)) {
      throw new DecisionError(`re-entry stage ${stage} is not allowed`);
    }
    body.reentry_stage = stage;
  }
  if (option === 'answer') {
    if (!form.answer.trim()) {
      throw new DecisionError('an answer is required');
    }
    body.answer = form.answer;
  }
  if (option === 'edit') {
    if (form.plan === null || typeof form.plan !== 'object' || Array.isArray(form.plan)) {
      throw new DecisionError('an edited plan is required');
    }
    body.plan = form.plan as Record<string, unknown>;
  }
  if (WITH_COMMENTS.includes(option) && comments.length > 0) {
    body.inline_comments = comments;
  }
  return body;
}
