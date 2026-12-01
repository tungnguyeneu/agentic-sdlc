import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { of, throwError } from 'rxjs';

import { ApiService } from '../api/api.service';
import { ApprovalOut, RepositoryOut, RunOut } from '../api/models';
import { Overview } from './overview';

const HOSTILE = '<img src=x onerror=alert(1)>';

const run = (extra: Partial<RunOut>): RunOut => ({
  id: 1,
  job_id: 1,
  work_item_id: 1,
  repository_id: 2,
  status: 'DONE',
  current_stage: null,
  error: null,
  created_at: '2026-12-01T10:00:00Z',
  started_at: '2026-12-01T10:00:00Z',
  ended_at: '2026-12-01T10:20:00Z',
  stages: [],
  pr_url: null,
  pending_approval_id: null,
  request_text: 'Add multi-language greetings\nmore',
  run_branch: 'agent/wi-1',
  repository_name: 'spring-sample',
  job_kind: 'initial',
  launcher: 'local',
  ...extra,
});

const approval = (extra: Partial<ApprovalOut>): ApprovalOut => ({
  id: 14,
  run_id: 6,
  stage: 'pr',
  kind: 'pre_pr',
  status: 'pending',
  summary: 'All gates green',
  options: ['approve', 'request_changes', 'reject'],
  allowed_reentry: {},
  artifacts: [],
  checkpoint_sha: null,
  suggested_reentry: null,
  question: null,
  choices: [],
  requested_at: new Date(Date.now() - 4 * 60_000).toISOString(),
  expires_at: '2026-12-08T10:00:00Z',
  decided_by: null,
  decided_at: null,
  decision: null,
  comment: null,
  reentry_stage: null,
  inline_comments: [],
  plan: null,
  answer: null,
  ...extra,
});

const repo: RepositoryOut = {
  id: 2,
  name: 'spring-sample',
  url: 'http://localhost:3000/sdlc/spring-sample.git',
  stack: 'java',
  build_tool: 'gradle',
  autonomy_level: 'standard',
  config: {},
  created_at: '2026-12-01T10:00:00Z',
};

const ENDED_RUNS = Array.from({ length: 10 }, (_, i) => run({ id: 20 + i }));

const RUNS: RunOut[] = [
  run({ id: 6, status: 'AWAITING_APPROVAL', current_stage: 'pr', ended_at: null, pending_approval_id: 14 }),
  run({ id: 7, status: 'RUNNING', current_stage: 'tests', ended_at: null, launcher: 'docker', request_text: HOSTILE }),
  run({ id: 4, pr_url: 'http://localhost:3000/sdlc/spring-sample/pulls/21' }),
  run({ id: 3, status: 'FAILED', error: 'agent stopped: stuck\ntraceback' }),
  ...ENDED_RUNS,
];

async function render(data: { approvals: ApprovalOut[]; runs: RunOut[]; repos: RepositoryOut[] }): Promise<HTMLElement> {
  TestBed.configureTestingModule({
    imports: [Overview],
    providers: [
      provideRouter([]),
      {
        provide: ApiService,
        useValue: {
          approvals: () => of(data.approvals),
          runs: () => of(data.runs),
          repositories: () => of(data.repos),
        },
      },
    ],
  });
  const fixture = TestBed.createComponent(Overview);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return fixture.nativeElement as HTMLElement;
}

const full = () => render({ approvals: [approval({}), approval({ id: 15, run_id: 99, kind: 'question', requested_at: new Date(Date.now() - 6 * 60_000).toISOString() })], runs: RUNS, repos: [repo] });

describe('Overview', () => {
  it('lists what needs you, with run context and the action', async () => {
    const el = await full();
    const needs = el.querySelectorAll('.need');
    expect(needs.length).toBe(2);
    const first = needs[0] as HTMLElement;
    expect(first.textContent).toContain('Pre-PR approval');
    expect(first.textContent).toContain('run #6 · spring-sample · local');
    expect(first.textContent).toContain('waiting 4 min');
    expect(first.textContent).toContain('Add multi-language greetings');
    const action = first.querySelector('a.action') as HTMLAnchorElement;
    expect(action.textContent?.trim()).toBe('Review changes');
    expect(action.getAttribute('href')).toBe('/approvals/14');
  });

  it('still shows an approval whose run is not among the loaded runs', async () => {
    const el = await full();
    const card = el.querySelectorAll('.need')[1] as HTMLElement;
    expect(card.textContent).toContain('run #99');
    expect(card.querySelector('a.action')?.textContent?.trim()).toBe('Answer');
    expect(card.querySelector('a.open-run')?.getAttribute('href')).toBe('/runs/99');
  });

  it('lists active runs with a nine-segment pipeline strip', async () => {
    const el = await full();
    const rows = [...el.querySelectorAll<HTMLAnchorElement>('a.active-run')];
    expect(rows.map((r) => r.getAttribute('href'))).toEqual(['/runs/6', '/runs/7']);
    expect(rows[0].querySelectorAll('.seg').length).toBe(9);
    expect(rows[0].querySelectorAll('.seg.waiting').length).toBe(0); // no stage rows yet
  });

  it('lists at most eight finished runs, with error lines and PR links', async () => {
    const el = await full();
    const rows = [...el.querySelectorAll<HTMLElement>('.finished')];
    expect(rows.length).toBe(8);
    const failed = rows.find((r) => r.textContent?.includes('#3'));
    expect(failed?.textContent).toContain('agent stopped: stuck');
    expect(failed?.textContent).not.toContain('traceback');
    const done = rows.find((r) => r.textContent?.includes('#4'));
    expect(done?.querySelector('a.pr-link')?.getAttribute('href')).toBe('http://localhost:3000/sdlc/spring-sample/pulls/21');
  });

  it('lists repositories with a start-run link', async () => {
    const el = await full();
    const repos = el.querySelectorAll('.repo');
    expect(repos.length).toBe(1);
    expect(repos[0].textContent).toContain('standard');
    const start = [...repos[0].querySelectorAll('a')].find((a) => a.textContent?.includes('Start run'));
    expect(start?.getAttribute('href')).toBe('/runs/new?repo=2');
  });

  it('says when what needs you could not be loaded, instead of an empty inbox', async () => {
    TestBed.configureTestingModule({
      imports: [Overview],
      providers: [
        provideRouter([]),
        {
          provide: ApiService,
          useValue: {
            approvals: () => throwError(() => new Error('down')),
            runs: () => of(RUNS),
            repositories: () => of([repo]),
          },
        },
      ],
    });
    const fixture = TestBed.createComponent(Overview);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const text = (fixture.nativeElement as HTMLElement).textContent ?? '';
    expect(text).not.toContain('Nothing waits for you.');
    expect(text).toContain('Could not load the pending approvals');
    expect((fixture.nativeElement as HTMLElement).querySelectorAll('a.active-run').length).toBe(2);
  });

  it('shows empty states', async () => {
    const el = await render({ approvals: [], runs: [], repos: [] });
    const text = el.textContent ?? '';
    expect(text).toContain('Nothing waits for you.');
    expect(text).toContain('No active runs.');
    expect(text).toContain('No finished runs yet.');
    expect(text).toContain('No repositories yet.');
  });

  it('renders hostile request text as text', async () => {
    const el = await full();
    expect(el.querySelector('img')).toBeNull();
    expect(el.textContent).toContain(HOSTILE);
  });
});
