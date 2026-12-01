import { approval } from '../../testing/approvals';
import { DecisionError, DecisionForm, buildDecision, needsReentry, reentryChoices } from './decision';

const form = (extra: Partial<DecisionForm> = {}): DecisionForm => ({
  comment: '',
  reentry: null,
  answer: '',
  plan: null,
  ...extra,
});

describe('decision', () => {
  it('lists re-entry choices per option', () => {
    expect(reentryChoices(approval(), 'request_changes')).toEqual(['plan', 'tests', 'implement']);
    expect(reentryChoices(approval(), 'approve')).toEqual([]);
    expect(needsReentry('retry')).toBe(true);
    expect(needsReentry('approve')).toBe(false);
  });

  it('uses the suggested re-entry stage, or asks for one', () => {
    expect(buildDecision(approval(), 'request_changes', form({ comment: ' x ' }), [])).toEqual({
      decision: 'request_changes',
      comment: 'x',
      reentry_stage: 'implement',
    });
    expect(() => buildDecision(approval({ suggested_reentry: null }), 'request_changes', form(), [])).toThrow(
      new DecisionError('choose a re-entry stage'),
    );
    expect(() => buildDecision(approval(), 'request_changes', form({ reentry: 'sonar' }), [])).toThrow(DecisionError);
    expect(buildDecision(approval(), 'request_changes', form({ reentry: 'plan' }), []).reentry_stage).toBe('plan');
  });

  it('needs an answer for a question', () => {
    const question = approval({ kind: 'question', options: ['answer', 'abort'], question: 'Which port?' });
    expect(() => buildDecision(question, 'answer', form({ answer: '  ' }), [])).toThrow(DecisionError);
    const body = buildDecision(question, 'answer', form({ answer: '8080' }), []);
    expect(body).toEqual({ decision: 'answer', comment: '', answer: '8080' });
  });

  it('needs a plan for an edit', () => {
    const plan = approval({ kind: 'plan', options: ['approve', 'edit', 'request_changes', 'reject'] });
    expect(() => buildDecision(plan, 'edit', form(), [])).toThrow(DecisionError);
    expect(buildDecision(plan, 'edit', form({ plan: { title: 't' } }), []).plan).toEqual({ title: 't' });
  });

  it('refuses an option that is not offered', () => {
    expect(() => buildDecision(approval(), 'edit', form(), [])).toThrow(DecisionError);
  });

  it('sends inline comments only with request_changes and retry', () => {
    const comments = [{ text: 'rename', file: 'src/A.java', line: 3 }];
    expect(buildDecision(approval(), 'request_changes', form(), comments).inline_comments).toEqual(comments);
    expect(buildDecision(approval(), 'approve', form(), comments).inline_comments).toBeUndefined();
  });
});
