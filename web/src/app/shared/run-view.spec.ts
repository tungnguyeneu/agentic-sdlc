import { RepositoryOut, RunOut, StageOut } from '../api/models';
import { elapsed, expectedApprovals, pipelineSteps, runTitle } from './run-view';

const NOW = new Date('2026-12-01T11:00:00Z');

const row = (s: Partial<StageOut>): StageOut => ({
  stage: 'plan',
  attempt: 1,
  status: 'passed',
  summary: null,
  checkpoint_sha: null,
  started_at: '2026-12-01T10:00:00Z',
  ended_at: '2026-12-01T10:02:10Z',
  input_tokens: null,
  output_tokens: null,
  cost_usd: null,
  ...s,
});

const run = (extra: Partial<RunOut> = {}): RunOut => ({
  id: 6,
  job_id: 6,
  work_item_id: 5,
  repository_id: 2,
  status: 'RUNNING',
  current_stage: null,
  error: null,
  created_at: '2026-12-01T10:00:00Z',
  started_at: '2026-12-01T10:00:00Z',
  ended_at: null,
  stages: [],
  pr_url: null,
  pending_approval_id: null,
  request_text: 'x',
  run_branch: 'agent/wi-5',
  repository_name: 'spring-sample',
  job_kind: 'initial',
  launcher: 'local',
  ...extra,
});

const repo = (extra: Partial<RepositoryOut> = {}): RepositoryOut => ({
  id: 2,
  name: 'spring-sample',
  url: 'http://localhost:3000/sdlc/spring-sample.git',
  stack: 'java',
  build_tool: 'gradle',
  autonomy_level: 'standard',
  config: {},
  created_at: '2026-12-01T10:00:00Z',
  ...extra,
});

describe('runTitle', () => {
  it('takes the first non-empty line', () => {
    expect(runTitle('\n\n  Add x\nmore')).toBe('Add x');
  });

  it('cuts long lines at 120 characters', () => {
    const title = runTitle('a'.repeat(200));
    expect(title.length).toBe(120);
    expect(title.endsWith('…')).toBe(true);
  });

  it('names an empty request', () => {
    expect(runTitle('  \n ')).toBe('(no request)');
  });
});

describe('elapsed', () => {
  it('formats seconds, minutes and hours', () => {
    expect(elapsed('2026-12-01T10:00:00Z', '2026-12-01T10:00:45Z')).toBe('45 s');
    expect(elapsed('2026-12-01T10:00:00Z', '2026-12-01T10:14:20Z')).toBe('14 min');
    expect(elapsed('2026-12-01T10:00:00Z', '2026-12-01T12:05:00Z')).toBe('2 h 5 min');
  });

  it('runs to now when there is no end', () => {
    expect(elapsed('2026-12-01T10:46:00Z', null, NOW)).toBe('14 min');
  });
});

describe('pipelineSteps', () => {
  it('has nine steps in pipeline order', () => {
    const steps = pipelineSteps(run(), NOW);
    expect(steps.map((s) => s.stage)).toEqual([
      'plan', 'tests', 'implement', 'build', 'style', 'coverage', 'review', 'sonar', 'pr',
    ]);
    expect(steps.every((s) => s.state === 'todo' && s.summary === '' && s.attempts === 0)).toBe(true);
  });

  it('shows a passed stage with its summary first line and duration', () => {
    const [plan] = pipelineSteps(run({ stages: [row({ summary: 'plan: 6 task(s)\nmore' })] }), NOW);
    expect(plan).toEqual({ stage: 'plan', state: 'passed', summary: 'plan: 6 task(s)', duration: '2 min', attempts: 1 });
  });

  it('cuts summaries at 80 characters', () => {
    const [plan] = pipelineSteps(run({ stages: [row({ summary: 'b'.repeat(100) })] }), NOW);
    expect(plan.summary.length).toBe(80);
  });

  it('uses the latest attempt after a retry', () => {
    const steps = pipelineSteps(
      run({
        stages: [
          row({ stage: 'implement', status: 'failed', summary: 'stuck' }),
          row({ stage: 'implement', attempt: 2, status: 'passed', summary: 'done' }),
        ],
      }),
      NOW,
    );
    expect(steps[2]).toMatchObject({ state: 'passed', summary: 'done', attempts: 2 });
  });

  it('marks the current stage of a run waiting for a human', () => {
    const steps = pipelineSteps(
      run({ status: 'AWAITING_APPROVAL', current_stage: 'pr', stages: [row({ stage: 'pr', status: 'running', ended_at: null })] }),
      NOW,
    );
    expect(steps[8].state).toBe('waiting');
  });

  it('marks a passed plan waiting for its approval', () => {
    const steps = pipelineSteps(run({ status: 'AWAITING_APPROVAL', current_stage: 'plan', stages: [row({})] }), NOW);
    expect(steps[0].state).toBe('waiting');
  });

  it('marks a failed stage waiting during an escalation', () => {
    const steps = pipelineSteps(
      run({ status: 'ESCALATED', current_stage: 'build', stages: [row({ stage: 'build', status: 'failed' })] }),
      NOW,
    );
    expect(steps[3].state).toBe('waiting');
  });

  it('shows stages after the current one as not yet run in this pass', () => {
    const steps = pipelineSteps(
      run({
        current_stage: 'implement',
        stages: [
          row({ stage: 'plan' }),
          row({ stage: 'tests' }),
          row({ stage: 'implement' }),
          row({ stage: 'build' }),
          row({ stage: 'coverage', status: 'failed', summary: 'coverage: 70%' }),
          row({ stage: 'implement', attempt: 2, status: 'running', ended_at: null }),
        ],
      }),
      NOW,
    );
    expect(steps[2]).toMatchObject({ state: 'running', attempts: 2 });
    expect(steps[3]).toMatchObject({ state: 'todo', summary: 'earlier pass: passed' });
    expect(steps[5]).toMatchObject({ state: 'todo', summary: 'earlier pass: failed' });
  });

  it('does not treat a parked run as ended', () => {
    const steps = pipelineSteps(
      run({ status: 'PARKED', current_stage: 'pr', stages: [row({ stage: 'pr', status: 'running', ended_at: null })] }),
      NOW,
    );
    expect(steps[8].state).toBe('waiting');
  });

  it('shows a running stage of an ended run as failed', () => {
    const steps = pipelineSteps(
      run({ status: 'FAILED', stages: [row({ stage: 'tests', status: 'running', ended_at: null })] }),
      NOW,
    );
    expect(steps[1].state).toBe('failed');
  });

  it('shows a running stage of a running run as running', () => {
    const steps = pipelineSteps(
      run({ current_stage: 'tests', stages: [row({ stage: 'tests', status: 'running', started_at: '2026-12-01T10:59:15Z', ended_at: null })] }),
      NOW,
    );
    expect(steps[1]).toMatchObject({ state: 'running', duration: '45 s' });
  });
});

describe('expectedApprovals', () => {
  const kinds = (r: RepositoryOut) => [...expectedApprovals(r)].sort();

  it('follows the autonomy level', () => {
    expect(kinds(repo({ autonomy_level: 'supervised' }))).toEqual(['plan', 'pre_pr', 'tests']);
    expect(kinds(repo({ autonomy_level: 'standard' }))).toEqual(['plan', 'pre_pr']);
    expect(kinds(repo({ autonomy_level: 'autonomous' }))).toEqual([]);
  });

  it('applies the optional gates', () => {
    expect(kinds(repo({ config: { optional_gates: { approve_tests: true } } }))).toEqual(['plan', 'pre_pr', 'tests']);
    expect(kinds(repo({ config: { optional_gates: { approve_plan: false } } }))).toEqual(['pre_pr']);
  });

  it('treats an unknown level as supervised', () => {
    expect(kinds(repo({ autonomy_level: 'other' as RepositoryOut['autonomy_level'] }))).toEqual(['plan', 'pre_pr', 'tests']);
  });
});
