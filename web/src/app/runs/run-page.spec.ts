import { TestBed } from '@angular/core/testing';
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
  return fixture.nativeElement as HTMLElement;
}

describe('RunPage', () => {
  it('renders hostile text as text', async () => {
    const line = { id: 1, ts: '2026-12-01T10:00:00Z', stage: 'plan' as const, level: 'info', text: HOSTILE };
    const el = await render(run(), [{ kind: 'log', line }]);
    expect(el.querySelector('img')).toBeNull();
    expect(el.textContent).toContain(HOSTILE);
    expect(el.querySelector('.logs')?.textContent).toContain(HOSTILE);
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
