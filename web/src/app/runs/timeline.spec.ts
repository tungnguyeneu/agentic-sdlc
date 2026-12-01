import { StageOut } from '../api/models';
import { timelineRows } from './timeline';

const stage = (s: Partial<StageOut>): StageOut => ({
  stage: 'build',
  attempt: 1,
  status: 'passed',
  summary: null,
  checkpoint_sha: null,
  started_at: '2026-12-01T10:00:00Z',
  ended_at: null,
  input_tokens: null,
  output_tokens: null,
  cost_usd: null,
  ...s,
});

describe('timelineRows', () => {
  it('keeps the result order and sums tokens', () => {
    const rows = timelineRows([
      stage({ stage: 'plan', input_tokens: 100, output_tokens: 20, cost_usd: 0.5 }),
      stage({ stage: 'build', status: 'failed', summary: 'build: 1 failure' }),
      stage({ stage: 'build', attempt: 2 }),
    ]);
    expect(rows.map((r) => [r.stage, r.attempt, r.status])).toEqual([
      ['plan', 1, 'passed'],
      ['build', 1, 'failed'],
      ['build', 2, 'passed'],
    ]);
    expect(rows[0].tokens).toBe(120);
    expect(rows[0].cost).toBe(0.5);
    expect(rows[1].tokens).toBeNull();
    expect(rows[1].summary).toBe('build: 1 failure');
  });
});
