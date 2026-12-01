import { ENDED, PIPELINE, RepositoryOut, RequestKind, RunOut, RunStatus, Stage, StageOut } from '../api/models';

/** Run states in which the current stage waits for a human. */
export const WAITING: readonly RunStatus[] = ['AWAITING_APPROVAL', 'AWAITING_INPUT', 'ESCALATED', 'PAUSED'];

/** The stage each approval kind belongs to. */
export const APPROVAL_STAGE: Record<'plan' | 'tests' | 'pre_pr', Stage> = { plan: 'plan', tests: 'tests', pre_pr: 'pr' };

const TITLE_MAX = 120;
const SUMMARY_MAX = 80;

export type StepState = 'passed' | 'failed' | 'running' | 'waiting' | 'todo';

export interface PipelineStep {
  stage: Stage;
  state: StepState;
  summary: string;
  duration: string;
  attempts: number;
}

function cut(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}

function firstLine(text: string): string {
  return (
    text
      .split('\n')
      .map((line) => line.trim())
      .find((line) => line.length > 0) ?? ''
  );
}

/** The first non-empty line of a request, at most 120 characters. */
export function runTitle(request: string): string {
  const line = firstLine(request);
  return line ? cut(line, TITLE_MAX) : '(no request)';
}

/** "45 s", "14 min", "2 h 5 min" between two instants (to `now` when there is no end). */
export function elapsed(from: string, to?: string | null, now: Date = new Date()): string {
  const end = to ? new Date(to).getTime() : now.getTime();
  const seconds = Math.max(0, Math.round((end - new Date(from).getTime()) / 1000));
  if (seconds < 60) {
    return `${seconds} s`;
  }
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    return `${minutes} min`;
  }
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

function stepState(run: RunOut, latest: StageOut | undefined): StepState {
  if (!latest) {
    return 'todo';
  }
  if (latest.status !== 'running') {
    return latest.status;
  }
  if (ENDED.includes(run.status)) {
    return 'failed';
  }
  if (WAITING.includes(run.status) && run.current_stage === latest.stage) {
    return 'waiting';
  }
  return 'running';
}

/** One step per pipeline stage, from the latest attempt of each (retries and re-entries add attempts). */
export function pipelineSteps(run: RunOut, now: Date = new Date()): PipelineStep[] {
  return PIPELINE.map((stage) => {
    const rows = run.stages.filter((s) => s.stage === stage);
    const latest = rows.at(-1);
    return {
      stage,
      state: stepState(run, latest),
      summary: latest ? cut(firstLine(latest.summary ?? ''), SUMMARY_MAX) : '',
      duration: latest ? elapsed(latest.started_at, latest.ended_at, now) : '',
      attempts: rows.length,
    };
  });
}

const APPROVAL_KINDS: Record<string, RequestKind[]> = {
  supervised: ['plan', 'tests', 'pre_pr'],
  standard: ['plan', 'pre_pr'],
  autonomous: [],
};

/** The approvals a run on this repository asks for. */
export function expectedApprovals(repo: RepositoryOut): Set<RequestKind> {
  // Mirrors sdlc_contract.human.required_approvals: keep in sync.
  const kinds = new Set(APPROVAL_KINDS[repo.autonomy_level] ?? APPROVAL_KINDS['supervised']);
  const gates = (repo.config['optional_gates'] ?? {}) as { approve_tests?: boolean; approve_plan?: boolean };
  if (gates.approve_tests === true) {
    kinds.add('tests');
  }
  if (gates.approve_plan === false) {
    kinds.delete('plan');
  }
  return kinds;
}
