import { HttpErrorResponse } from '@angular/common/http';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { of, throwError } from 'rxjs';

import { ApiService } from '../api/api.service';
import { RunOut, RunStatus } from '../api/models';
import { FollowUpForm } from './follow-up-form';

function run(status: RunStatus, id = 5): RunOut {
  return {
    id,
    job_id: id,
    work_item_id: 3,
    repository_id: 1,
    status,
    current_stage: null,
    error: null,
    created_at: '2026-12-01T10:00:00Z',
    started_at: null,
    ended_at: null,
    stages: [],
    pr_url: null,
    pending_approval_id: null,
    request_text: 'x',
    run_branch: 'agent/wi-3',
    repository_name: 'sample',
    job_kind: 'initial',
    launcher: 'docker',
  };
}

async function render(status: RunStatus, result: () => unknown = () => of(run('QUEUED', 8))) {
  const api = { createFollowUp: vi.fn(() => result()) };
  TestBed.configureTestingModule({
    imports: [FollowUpForm],
    providers: [provideRouter([]), { provide: ApiService, useValue: api }],
  });
  const fixture = TestBed.createComponent(FollowUpForm);
  fixture.componentRef.setInput('run', run(status));
  fixture.detectChanges();
  await fixture.whenStable();
  return { fixture, api, el: fixture.nativeElement as HTMLElement };
}

describe('FollowUpForm', () => {
  it('posts the request and entry stage, then opens the new run', async () => {
    const { fixture, api } = await render('DONE');
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    fixture.componentInstance.requestText.set('add a farewell endpoint');
    fixture.componentInstance.entryStage.set('implement');
    fixture.detectChanges();
    (fixture.nativeElement.querySelector('button.follow-up') as HTMLButtonElement).click();
    expect(api.createFollowUp).toHaveBeenCalledWith(3, {
      request_text: 'add a farewell endpoint',
      entry_stage: 'implement',
    });
    expect(navigate).toHaveBeenCalledWith(['/runs', 8]);
  });

  it('sends the launcher only when one is chosen', async () => {
    const { fixture, api } = await render('DONE');
    vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    fixture.componentInstance.requestText.set('more');
    fixture.componentInstance.launcher.set('local');
    fixture.detectChanges();
    (fixture.nativeElement.querySelector('button.follow-up') as HTMLButtonElement).click();
    expect(api.createFollowUp).toHaveBeenCalledWith(3, { request_text: 'more', entry_stage: 'plan', launcher: 'local' });
  });

  it('shows a 409 detail', async () => {
    const error = new HttpErrorResponse({ status: 409, error: { detail: 'the work item already has a queued job' } });
    const { fixture, el } = await render('FAILED', () => throwError(() => error));
    fixture.componentInstance.requestText.set('again');
    fixture.detectChanges();
    (el.querySelector('button.follow-up') as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(el.textContent).toContain('the work item already has a queued job');
  });

  it('is shown only for DONE or FAILED runs', async () => {
    expect((await render('RUNNING')).el.querySelector('form')).toBeNull();
    TestBed.resetTestingModule();
    expect((await render('FAILED')).el.querySelector('form')).not.toBeNull();
  });
});
