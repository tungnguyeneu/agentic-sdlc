import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { ConfirmationService, MessageService } from 'primeng/api';
import { of } from 'rxjs';

import { ApiService } from '../api/api.service';
import { RunOut } from '../api/models';
import { RUN_EVENTS, RunEvent } from '../api/run-events';
import { RunPage } from './run-page';

const HOSTILE = '<img src=x onerror=alert(1)>';

function run(extra: Partial<RunOut> = {}): RunOut {
  return {
    id: 5,
    job_id: 5,
    work_item_id: 5,
    repository_id: 1,
    status: 'RUNNING',
    current_stage: 'plan',
    error: null,
    created_at: '2026-12-01T10:00:00Z',
    started_at: null,
    ended_at: null,
    stages: [],
    pr_url: null,
    pending_approval_id: null,
    request_text: HOSTILE,
    run_branch: 'agent/wi-5',
    repository_name: 'sample',
    job_kind: 'initial',
    launcher: 'local',
    ...extra,
  };
}

async function render(r: RunOut, events: RunEvent[] = []): Promise<HTMLElement> {
  return (await renderFixture(r, events)).nativeElement as HTMLElement;
}

async function renderFixture(r: RunOut, events: RunEvent[] = []): Promise<ComponentFixture<RunPage>> {
  TestBed.configureTestingModule({
    imports: [RunPage],
    providers: [
      provideRouter([]),
      MessageService,
      ConfirmationService,
      {
        provide: ApiService,
        useValue: { run: () => of(r), artifacts: () => of([]), cancelRun: () => of(r), messages: () => of([]) },
      },
      { provide: RUN_EVENTS, useValue: () => of(...events) },
    ],
  });
  const fixture = TestBed.createComponent(RunPage);
  fixture.componentRef.setInput('id', '5');
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return fixture;
}

describe('RunPage', () => {
  it('renders hostile text as text', async () => {
    const line = { id: 1, ts: '2026-12-01T10:00:00Z', stage: 'plan' as const, level: 'info', text: HOSTILE };
    const el = await render(run(), [{ kind: 'log', line }]);
    expect(el.querySelector('img')).toBeNull();
    expect(el.textContent).toContain(HOSTILE);
    expect(el.querySelector('.logs')?.textContent).toContain(HOSTILE);
  });

  it('puts the run title and status in the heading', async () => {
    const el = await render(run({ request_text: 'Add greetings\nmore', status: 'AWAITING_APPROVAL' }));
    const h1 = el.querySelector('h1') as HTMLElement;
    expect(h1.textContent).toContain('Add greetings');
    expect(h1.querySelector('p-tag')?.textContent).toContain('AWAITING_APPROVAL');
  });

  it('shows the nine pipeline steps with their state', async () => {
    const pr = { stage: 'pr' as const, attempt: 1, status: 'running' as const, summary: null, checkpoint_sha: null,
      started_at: '2026-12-01T10:00:00Z', ended_at: null, input_tokens: null, output_tokens: null, cost_usd: null };
    const el = await render(run({ status: 'AWAITING_APPROVAL', current_stage: 'pr', stages: [pr] }));
    const steps = el.querySelectorAll('.stepper .step');
    expect(steps.length).toBe(9);
    expect(steps[8].classList).toContain('waiting');
    expect(steps[8].classList).toContain('pr');
  });

  it('shows a banner with the pending approval', async () => {
    const el = await render(run({ pending_approval_id: 7 }));
    const link = el.querySelector('.approval-banner a.approval-link') as HTMLAnchorElement;
    expect(link.getAttribute('href')).toBe('/approvals/7');
    expect(link.textContent).toContain('Open pending approval');
  });

  it('links the work item in the breadcrumb', async () => {
    const el = await render(run());
    const crumb = [...el.querySelectorAll('nav[aria-label="Breadcrumb"] a')].find((a) => a.textContent?.includes('Work item #5'));
    expect(crumb?.getAttribute('href')).toBe('/work-items/5');
  });

  it('filters the log by stage and by warnings', async () => {
    const plan = { id: 1, ts: '2026-12-01T10:00:00Z', stage: 'plan' as const, level: 'info', text: 'planning' };
    const impl = { id: 2, ts: '2026-12-01T10:01:00Z', stage: 'implement' as const, level: 'warning', text: 'retrying' };
    const fixture = await renderFixture(run(), [{ kind: 'log', line: plan }, { kind: 'log', line: impl }]);
    const el = fixture.nativeElement as HTMLElement;
    const chip = (name: string) =>
      [...el.querySelectorAll<HTMLButtonElement>('.filters button')].find((b) => b.textContent?.trim() === name)!;
    const lines = () => el.querySelectorAll('.logs .line').length;
    expect(lines()).toBe(2);
    chip('Warnings').click();
    fixture.detectChanges();
    expect(lines()).toBe(1);
    expect(chip('Warnings').getAttribute('aria-pressed')).toBe('true');
    chip('plan').click();
    fixture.detectChanges();
    expect(el.querySelector('.logs .line')?.textContent).toContain('planning');
    chip('All').click();
    fixture.detectChanges();
    expect(lines()).toBe(2);
  });

  it('stops following the log when the user scrolls up', async () => {
    const fixture = await renderFixture(run());
    const page = fixture.componentInstance;
    const el = fixture.nativeElement as HTMLElement;
    const follow = () => (el.querySelector('#follow') as HTMLInputElement).checked;
    expect(follow()).toBe(true);
    el.querySelector('.logs')!.dispatchEvent(new WheelEvent('wheel', { deltaY: -100 }));
    page.onScroll({ scrollTop: 0, clientHeight: 100, scrollHeight: 500 } as HTMLElement);
    fixture.detectChanges();
    await fixture.whenStable();
    expect(follow()).toBe(false);
    page.onScroll({ scrollTop: 400, clientHeight: 100, scrollHeight: 500 } as HTMLElement);
    fixture.detectChanges();
    await fixture.whenStable();
    expect(follow()).toBe(true);
  });

  it('keeps following when the page scrolls the log itself', async () => {
    const fixture = await renderFixture(run());
    const el = fixture.nativeElement as HTMLElement;
    // A new line arrived after the box scrolled: no user input, so the box is just one line short of the bottom.
    fixture.componentInstance.onScroll({ scrollTop: 380, clientHeight: 100, scrollHeight: 500 } as HTMLElement);
    fixture.detectChanges();
    await fixture.whenStable();
    expect((el.querySelector('#follow') as HTMLInputElement).checked).toBe(true);
  });

  it('keeps durations moving while the run is live', async () => {
    const fixture = await renderFixture(run({ started_at: '2026-12-01T10:00:00Z', ended_at: null }));
    fixture.componentInstance.now.set(new Date('2026-12-01T10:14:30Z'));
    fixture.detectChanges();
    await fixture.whenStable();
    expect((fixture.nativeElement as HTMLElement).querySelector('.meta')?.textContent).toContain('14 min');
  });

  it('shows the launcher', async () => {
    const el = await render(run({ launcher: 'docker' }));
    expect(el.querySelector('.launcher')?.textContent).toContain('docker');
  });

  it('shows approval and PR links', async () => {
    const el = await render(run({ pending_approval_id: 7, pr_url: 'http://localhost:3000/sdlc/r/pulls/1' }));
    expect(el.querySelector('a[href="/approvals/7"]')).not.toBeNull();
    const pr = el.querySelector('a.pr-link') as HTMLAnchorElement;
    expect(pr.href).toBe('http://localhost:3000/sdlc/r/pulls/1');
    expect(pr.rel).toContain('noopener');
    expect(pr.target).toBe('_blank');
  });

  it('offers cancel only in a cancellable state', async () => {
    expect((await render(run({ status: 'AWAITING_APPROVAL' }))).querySelector('.cancel')).not.toBeNull();
    TestBed.resetTestingModule();
    expect((await render(run({ status: 'RUNNING' }))).querySelector('.cancel')).toBeNull();
  });

  it('cancels a paused run through the mailbox, so the paused worker stops cleanly', async () => {
    const posted: unknown[] = [];
    const cancelRun = vi.fn(() => of(run()));
    TestBed.configureTestingModule({
      imports: [RunPage],
      providers: [
        provideRouter([]),
        MessageService,
        ConfirmationService,
        {
          provide: ApiService,
          useValue: {
            run: () => of(run({ status: 'PAUSED', work_item_id: 9 })),
            artifacts: () => of([]),
            cancelRun,
            messages: () => of([]),
            postMessage: (id: number, body: unknown) => {
              posted.push([id, body]);
              return of({});
            },
          },
        },
        { provide: RUN_EVENTS, useValue: () => of() },
      ],
    });
    const confirm = TestBed.inject(ConfirmationService);
    vi.spyOn(confirm, 'confirm').mockImplementation((c) => {
      c.accept?.();
      return confirm;
    });
    const fixture = TestBed.createComponent(RunPage);
    fixture.componentRef.setInput('id', '5');
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const button = (fixture.nativeElement as HTMLElement).querySelector('.cancel button') as HTMLButtonElement;
    expect(button).not.toBeNull();
    button.click();
    expect(posted).toEqual([[9, { type: 'cancel', body: '' }]]);
    expect(cancelRun).not.toHaveBeenCalled();
  });

  it('links the work item and offers a follow-up only when the run ended DONE or FAILED', async () => {
    const el = await render(run({ status: 'DONE' }));
    expect(el.querySelector('a.work-item-link')?.getAttribute('href')).toBe('/work-items/5');
    expect(el.querySelector('sdlc-follow-up-form')).not.toBeNull();
    expect(el.querySelector('sdlc-mailbox-panel')).not.toBeNull();
    TestBed.resetTestingModule();
    expect((await render(run({ status: 'RUNNING' }))).querySelector('sdlc-follow-up-form')).toBeNull();
  });
});
