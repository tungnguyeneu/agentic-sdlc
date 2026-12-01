import { InjectionToken } from '@angular/core';
import { Observable } from 'rxjs';

import { ENDED, LogLine, RunState } from './models';

export type RunEvent = { kind: 'log'; line: LogLine } | { kind: 'run'; state: RunState };
export type RunEventsFn = (runId: number) => Observable<RunEvent>;

const CLOSED = 2; // EventSource.CLOSED (jsdom has no EventSource)

/**
 * A run's server-sent events as an Observable. The browser reconnects a dropped stream by itself and the server
 * resumes after `Last-Event-ID`; once a run has ended the server closes the stream and this completes.
 */
export function runEvents(
  runId: number,
  source: (url: string) => EventSource = (url) => new EventSource(url),
): Observable<RunEvent> {
  return new Observable<RunEvent>((subscriber) => {
    const es = source(`/api/runs/${runId}/events`);
    let ended = false;
    es.addEventListener('log', (e) => {
      subscriber.next({ kind: 'log', line: JSON.parse((e as MessageEvent<string>).data) as LogLine });
    });
    es.addEventListener('run', (e) => {
      const state = JSON.parse((e as MessageEvent<string>).data) as RunState;
      ended = ENDED.includes(state.status);
      subscriber.next({ kind: 'run', state });
    });
    es.onerror = () => {
      if (ended || es.readyState === CLOSED) {
        es.close();
        subscriber.complete();
      }
    };
    return () => es.close();
  });
}

/** Injected so tests can replace the stream. */
export const RUN_EVENTS = new InjectionToken<RunEventsFn>('RUN_EVENTS', {
  providedIn: 'root',
  factory: () => (runId: number) => runEvents(runId),
});
