import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';

import { ApiService } from '../api/api.service';
import { MessageOut } from '../api/models';
import { MailboxPanel } from './mailbox-panel';

const HOSTILE = '<img src=x onerror=alert(1)>';

function message(extra: Partial<MessageOut> = {}): MessageOut {
  return {
    id: 1,
    work_item_id: 5,
    run_id: 9,
    type: 'info',
    body: 'use UTC',
    sender: 'me',
    status: 'applied',
    note: 'shown to the tests agent',
    created_at: '2026-12-01T10:00:00Z',
    delivered_at: null,
    settled_at: null,
    ...extra,
  };
}

async function render(messages: MessageOut[]) {
  const api = {
    messages: vi.fn(() => of(messages)),
    postMessage: vi.fn(() => of(message({ id: 2, status: 'pending', note: null }))),
  };
  TestBed.configureTestingModule({ imports: [MailboxPanel], providers: [{ provide: ApiService, useValue: api }] });
  const fixture = TestBed.createComponent(MailboxPanel);
  fixture.componentRef.setInput('workItemId', 5);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return { fixture, api, el: fixture.nativeElement as HTMLElement };
}

describe('MailboxPanel', () => {
  it('posts an info message and reloads', async () => {
    const { fixture, api } = await render([]);
    fixture.componentInstance.type.set('info');
    fixture.componentInstance.body.set('use UTC');
    fixture.detectChanges();
    (fixture.nativeElement.querySelector('button.send') as HTMLButtonElement).click();
    expect(api.postMessage).toHaveBeenCalledWith(5, { type: 'info', body: 'use UTC' });
    expect(api.messages).toHaveBeenCalledTimes(2);
  });

  it('disables Send for an instruction without a body', async () => {
    const { fixture, el } = await render([]);
    fixture.componentInstance.type.set('instruction');
    fixture.componentInstance.body.set('  ');
    fixture.detectChanges();
    expect((el.querySelector('button.send') as HTMLButtonElement).disabled).toBe(true);
    fixture.componentInstance.type.set('pause');
    fixture.detectChanges();
    expect((el.querySelector('button.send') as HTMLButtonElement).disabled).toBe(false);
  });

  it('lists messages with status and note, hostile text as text', async () => {
    const { el } = await render([
      message(),
      message({ id: 2, type: 'resume', body: HOSTILE, status: 'rejected', note: 'the run is not paused' }),
    ]);
    const rows = el.querySelectorAll('.message');
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain('applied');
    expect(rows[0].textContent).toContain('shown to the tests agent');
    expect(rows[1].textContent).toContain('rejected');
    expect(rows[1].textContent).toContain('the run is not paused');
    expect(el.querySelector('img')).toBeNull();
    expect(el.textContent).toContain(HOSTILE);
  });

  it('reloads when the refresh input changes', async () => {
    const { fixture, api } = await render([]);
    fixture.componentRef.setInput('refresh', 1);
    fixture.detectChanges();
    await fixture.whenStable();
    expect(api.messages).toHaveBeenCalledTimes(2);
  });
});
