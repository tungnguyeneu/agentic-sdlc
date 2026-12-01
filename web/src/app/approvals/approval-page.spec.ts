import { HttpErrorResponse } from '@angular/common/http';
import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { Observable, Subject, of } from 'rxjs';

import { approval } from '../../testing/approvals';
import { ApiService } from '../api/api.service';
import { ApprovalOut } from '../api/models';
import { ApprovalPage } from './approval-page';

@Component({ template: '' })
class Blank {}

async function render(current: ApprovalOut, decide: () => Observable<ApprovalOut>, after?: ApprovalOut) {
  let calls = 0;
  const api = {
    approval: vi.fn(() => of(calls++ === 0 || !after ? current : after)),
    decide: vi.fn(decide),
    artifactText: () => of(''),
    artifacts: () => of([]),
  };
  TestBed.configureTestingModule({
    imports: [ApprovalPage],
    providers: [provideRouter([{ path: 'runs/:id', component: Blank }]), { provide: ApiService, useValue: api }],
  });
  const fixture = TestBed.createComponent(ApprovalPage);
  fixture.componentRef.setInput('id', '4');
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return { fixture, api, el: fixture.nativeElement as HTMLElement };
}

function button(el: HTMLElement, label: string): HTMLButtonElement {
  const found = Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.trim() === label);
  if (!found) {
    throw new Error(`no button ${label}`);
  }
  return found;
}

describe('ApprovalPage', () => {
  it('puts the kind in the page heading and the decision form in the side panel', async () => {
    const { el } = await render(approval({ run_id: 5 }), () => of(approval()));
    expect(el.querySelector('h1')?.textContent).toContain('Pre-PR approval');
    expect(el.querySelector('aside.decision sdlc-decision-form')).not.toBeNull();
    expect(el.querySelector('aside.decision pre.summary')?.textContent).toContain('Ready for PR: Farewell');
    const runLink = [...el.querySelectorAll('a')].find((a) => a.textContent?.trim() === 'Run 5');
    expect(runLink?.getAttribute('href')).toBe('/runs/5');
  });

  it('shows the outcome in the side panel once decided', async () => {
    const decided = approval({ status: 'decided', decision: 'approve', decided_by: 'me' });
    const { el } = await render(decided, () => of(decided));
    expect(el.querySelector('aside.decision .outcome')?.textContent).toContain('approve by me');
    expect(el.querySelector('aside.decision sdlc-decision-form')).toBeNull();
  });

  it('shows 409 and reloads', async () => {
    const pending = new Subject<ApprovalOut>();
    const decidedElsewhere = approval({ status: 'decided', decision: 'approve', decided_by: 'me' });
    const { fixture, api, el } = await render(approval(), () => pending, decidedElsewhere);
    button(el, 'Approve').click();
    fixture.detectChanges();
    expect(button(el, 'Approve').disabled).toBe(true);
    pending.error(new HttpErrorResponse({ status: 409, error: { detail: 'approval 4 is decided' } }));
    fixture.detectChanges();
    expect(el.textContent).toContain('This request was already decided or expired');
    expect(el.textContent).toContain('approve by me');
    expect(api.approval).toHaveBeenCalledTimes(2);
  });

  it('sends one decision for a double submit', async () => {
    const pending = new Subject<ApprovalOut>();
    const plan = approval({ kind: 'plan', stage: 'plan', options: ['approve', 'edit', 'request_changes', 'reject'] });
    const { fixture, api } = await render(plan, () => pending);
    const page = fixture.componentInstance;
    page.submitEdit({ title: 'x' });
    page.submitEdit({ title: 'x' });
    expect(api.decide).toHaveBeenCalledTimes(1);
  });

  it('shows a 422 detail and keeps the form', async () => {
    const error = new HttpErrorResponse({ status: 422, error: { detail: 'invalid plan: 1 error(s)' } });
    const { fixture, el } = await render(approval(), () => new Observable((s) => s.error(error)));
    const comment = el.querySelector('textarea.comment') as HTMLTextAreaElement;
    comment.value = 'keep me';
    comment.dispatchEvent(new Event('input'));
    button(el, 'Request changes').click();
    fixture.detectChanges();
    expect(el.textContent).toContain('invalid plan: 1 error(s)');
    expect((el.querySelector('textarea.comment') as HTMLTextAreaElement).value).toBe('keep me');
  });

  it('question shows choices that fill the answer', async () => {
    const question = approval({
      kind: 'question',
      stage: 'implement',
      options: ['answer', 'abort'],
      allowed_reentry: {},
      suggested_reentry: null,
      question: 'Which port?',
      choices: ['8080', '9090'],
    });
    const { fixture, api, el } = await render(question, () => of(question));
    expect(el.textContent).toContain('Which port?');
    button(el, '9090').click();
    fixture.detectChanges();
    await fixture.whenStable();
    button(el, 'Send answer').click();
    expect(api.decide).toHaveBeenCalledWith(4, { decision: 'answer', comment: '', answer: '9090' });
  });

  it('shows a decided request read-only', async () => {
    const decided = approval({ status: 'decided', decision: 'approve', decided_by: 'me' });
    const { el } = await render(decided, () => of(decided));
    expect(el.textContent).toContain('approve by me');
    expect(el.querySelector('textarea.comment')).toBeNull();
  });
});
