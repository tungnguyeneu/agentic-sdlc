import { RunEvent, runEvents } from './run-events';

class FakeEventSource {
  static last: FakeEventSource;
  readyState = 1;
  closed = false;
  onerror: ((e: Event) => void) | null = null;
  private listeners = new Map<string, ((e: MessageEvent) => void)[]>();

  constructor(public url: string) {
    FakeEventSource.last = this;
  }

  addEventListener(type: string, fn: (e: MessageEvent) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), fn]);
  }

  emit(type: string, data: unknown): void {
    for (const fn of this.listeners.get(type) ?? []) {
      fn(new MessageEvent(type, { data: JSON.stringify(data) }));
    }
  }

  fail(readyState: number): void {
    this.readyState = readyState;
    this.onerror?.(new Event('error'));
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }
}

const source = (url: string) => new FakeEventSource(url) as unknown as EventSource;
const line = { id: 1, ts: 't', stage: 'plan', level: 'info', text: 'hello' };
const state = (status: string) => ({ status, current_stage: null, pending_approval_id: null, pr_url: null });

describe('runEvents', () => {
  it('emits logs and run states', () => {
    const seen: RunEvent[] = [];
    const sub = runEvents(3, source).subscribe((e) => seen.push(e));
    expect(FakeEventSource.last.url).toBe('/api/runs/3/events');
    FakeEventSource.last.emit('log', line);
    FakeEventSource.last.emit('run', state('RUNNING'));
    expect(seen).toEqual([
      { kind: 'log', line },
      { kind: 'run', state: state('RUNNING') },
    ]);
    sub.unsubscribe();
  });

  it('completes after a terminal state and closes', () => {
    let completed = false;
    runEvents(3, source).subscribe({ complete: () => (completed = true) });
    const es = FakeEventSource.last;
    es.fail(0); // a dropped connection: the browser reconnects, the stream goes on
    expect(completed).toBe(false);
    es.emit('run', state('DONE'));
    es.fail(0); // the server ended the stream
    expect(completed).toBe(true);
    expect(es.closed).toBe(true);
  });

  it('closes on unsubscribe', () => {
    const sub = runEvents(3, source).subscribe();
    sub.unsubscribe();
    expect(FakeEventSource.last.closed).toBe(true);
  });
});
