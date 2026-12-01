import { Component, computed, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { Tag } from 'primeng/tag';
import { catchError, exhaustMap, forkJoin, interval, of, scan, startWith } from 'rxjs';

import { ApiService } from '../api/api.service';
import { ApprovalOut, ENDED, RepositoryOut, RequestKind, RunOut, RunStatus } from '../api/models';

import { KIND_LABELS } from '../approvals/approval-page';
import { statusSeverity } from '../shared/status';
import { elapsed, pipelineSteps, runTitle } from '../shared/run-view';
import { INBOX_POLL_MS } from '../shell/shell';

export const ACTION_LABELS: Record<RequestKind, string> = {
  plan: 'Review plan',
  tests: 'Review tests',
  pre_pr: 'Review changes',
  question: 'Answer',
  escalation: 'Resolve',
  manual_fix: 'Resolve',
};

const SUMMARY_MAX = 240;
const FINISHED_MAX = 8;

interface Snapshot {
  approvals: ApprovalOut[] | null; // null: never loaded
  runs: RunOut[] | null;
  repos: RepositoryOut[] | null;
  failed: string[]; // what the last refresh could not load
}

const EMPTY: Snapshot = { approvals: null, runs: null, repos: null, failed: [] };

/** A refresh keeps the last good data of a call that failed and says which calls failed. */
function merge(previous: Snapshot, next: Omit<Snapshot, 'failed'>): Snapshot {
  const failed = (['approvals', 'runs', 'repos'] as const).filter((k) => next[k] === null);
  return {
    approvals: next.approvals ?? previous.approvals,
    runs: next.runs ?? previous.runs,
    repos: next.repos ?? previous.repos,
    failed: failed.map((k) => FAILED_LABELS[k]),
  };
}

const FAILED_LABELS = { approvals: 'the pending approvals', runs: 'the runs', repos: 'the repositories' };

/** "AWAITING_APPROVAL" -> "Awaiting approval". */
export function statusLabel(status: RunStatus): string {
  const words = status.toLowerCase().replace(/_/g, ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function firstLine(text: string | null): string {
  return (text ?? '').split('\n')[0];
}

/** Home page: what needs a human, what runs, what just finished, and the repositories. */
@Component({
  selector: 'sdlc-overview',
  imports: [RouterLink, Tag],
  template: `
    <div class="page">
      <div class="title">
        <h1>Overview</h1>
        <span class="muted">{{ needs().length }} need you · {{ active().length }} active</span>
      </div>

      @if (failed().length) {
        <p class="refresh-error" role="alert">Could not load {{ failed().join(', ') }}; retrying every few seconds.</p>
      }
      <section aria-labelledby="needs-h" class="section">
        <h2 id="needs-h">Needs you</h2>
        @if (!loaded()) {
          <p class="empty card">Loading…</p>
        } @else if (!approvalsLoaded()) {
          <p class="empty card error">Could not load the pending approvals.</p>
        } @else if (needs().length) {
          <div class="needs">
            @for (n of needs(); track n.id) {
              <div class="need card">
                <div class="need-head">
                  <span class="kind">{{ n.kind }}</span>
                  <span class="muted">{{ n.context }}</span>
                  <span class="muted wait">waiting {{ n.waiting }}</span>
                </div>
                <div class="need-title">{{ n.title }}</div>
                <div class="need-summary">{{ n.summary }}</div>
                <div class="need-actions">
                  <a class="button-link action" [routerLink]="['/approvals', n.id]">{{ n.action }}</a>
                  <a class="button-link secondary open-run" [routerLink]="['/runs', n.runId]">Open run</a>
                </div>
              </div>
            }
          </div>
        } @else {
          <p class="empty card">Nothing waits for you.</p>
        }
      </section>

      <section aria-labelledby="active-h" class="card table-card">
        <div class="card-head"><h2 id="active-h">Active runs</h2><a routerLink="/runs">All runs</a></div>
        @if (active().length) {
          <div class="scroll">
            @for (r of active(); track r.id) {
              <a class="active-run" [routerLink]="['/runs', r.id]">
                <span class="mono">#{{ r.id }}</span>
                <span class="who">
                  <span class="strong ellipsis">{{ r.title }}</span>
                  <span class="small muted">{{ r.status }}</span>
                </span>
                <span>{{ r.repo }}</span>
                <span><span class="chip">{{ r.launcher }}</span></span>
                <span class="strip-cell">
                  <span class="strip">
                    @for (s of r.steps; track s.stage) {
                      <span class="seg" [class]="'seg ' + s.state" [attr.title]="s.stage + ': ' + s.state"></span>
                    }
                  </span>
                  <span class="small muted">{{ r.stageText }}</span>
                </span>
                <span class="num">{{ r.elapsed }}</span>
              </a>
            }
          </div>
        } @else {
          <p class="empty">No active runs.</p>
        }
      </section>

      <div class="cols">
        <section aria-labelledby="done-h" class="card table-card col-main">
          <div class="card-head"><h2 id="done-h">Recently finished</h2></div>
          @for (r of finished(); track r.id) {
            <div class="finished">
              <p-tag [value]="r.status" [severity]="r.severity" />
              <a class="mono" [routerLink]="['/runs', r.id]">#{{ r.id }}</a>
              <span class="who">
                <span class="strong">{{ r.title }}</span>
                <span class="small muted">{{ r.detail }}</span>
              </span>
              @if (r.prUrl) {
                <a class="pr-link" [href]="r.prUrl" target="_blank" rel="noopener noreferrer">Pull request</a>
              }
            </div>
          } @empty {
            <p class="empty">No finished runs yet.</p>
          }
        </section>

        <section aria-labelledby="repos-h" class="card table-card col-side">
          <div class="card-head"><h2 id="repos-h">Repositories</h2><a routerLink="/repositories">Manage</a></div>
          @for (p of repos(); track p.id) {
            <div class="repo">
              <div class="repo-head">
                <span class="strong">{{ p.name }}</span>
                <span class="chip">{{ p.stack }}</span>
                <span class="small muted autonomy">{{ p.autonomy }}</span>
              </div>
              <span class="small muted">{{ p.runs }} recent run(s)</span>
              <span class="links">
                <a [routerLink]="['/runs/new']" [queryParams]="{ repo: p.id }">Start run</a>
                <a [routerLink]="['/repositories', p.id]">Settings</a>
              </span>
            </div>
          } @empty {
            <p class="empty">No repositories yet.</p>
          }
        </section>
      </div>
    </div>
  `,
  styles: `
    .title { display: flex; flex-wrap: wrap; align-items: baseline; gap: 12px; }
    .section { display: flex; flex-direction: column; gap: 12px; }
    .needs { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(340px, 100%), 1fr)); gap: 12px; }
    .refresh-error { margin: 0; padding: 10px 14px; border-radius: 8px; background: var(--sdlc-fail-bg);
                     color: var(--sdlc-fail-text); }
    .need { border-color: var(--sdlc-wait-border); display: flex; flex-direction: column; gap: 8px; }
    .need-head { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 13px; }
    .kind { background: var(--sdlc-wait-bg); color: var(--sdlc-wait-text); border-radius: 6px; padding: 2px 8px;
            font-weight: 600; font-size: 12px; }
    .wait { margin-left: auto; }
    .need-title { font-weight: 600; font-size: 15px; }
    .need-summary { color: var(--sdlc-text-2); white-space: pre-wrap; word-break: break-word; }
    .need-actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .table-card { padding: 0; overflow: hidden; }
    .card-head { display: flex; align-items: center; justify-content: space-between; padding: 14px 18px;
                 border-bottom: 1px solid var(--sdlc-border); }
    .scroll { overflow-x: auto; }
    .active-run { display: grid; grid-template-columns: 56px minmax(220px, 2fr) 130px 80px minmax(240px, 2fr) 80px;
                  gap: 12px; align-items: center; padding: 12px 18px; border-top: 1px solid var(--sdlc-border-soft);
                  color: var(--sdlc-text); text-decoration: none; min-width: 880px; }
    .active-run:first-child { border-top: 0; }
    .active-run:hover { background: var(--sdlc-ground); color: var(--sdlc-text); }
    .who { display: flex; flex-direction: column; gap: 2px; min-width: 0; flex: 1; }
    .strong { font-weight: 600; }
    .ellipsis { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .small { font-size: 12px; }
    .chip { border: 1px solid #d3d8e0; border-radius: 6px; padding: 1px 8px; font-size: 12px;
            color: var(--sdlc-text-2); }
    .strip-cell { display: flex; flex-direction: column; gap: 6px; }
    .strip { display: grid; grid-template-columns: repeat(9, minmax(0, 1fr)); gap: 3px; }
    .seg { height: 6px; border-radius: 3px; background: var(--sdlc-seg-todo); }
    .seg.passed { background: var(--sdlc-seg-passed); }
    .seg.running { background: var(--sdlc-seg-running); }
    .seg.waiting { background: var(--sdlc-seg-waiting); }
    .seg.failed { background: var(--sdlc-seg-failed); }
    .num { font-variant-numeric: tabular-nums; color: var(--sdlc-text-2); }
    .finished { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; padding: 12px 18px;
                border-top: 1px solid var(--sdlc-border-soft); }
    .finished .who { min-width: 200px; }
    .repo { display: flex; flex-direction: column; gap: 6px; padding: 14px 18px;
            border-top: 1px solid var(--sdlc-border-soft); }
    .repo-head { display: flex; align-items: center; gap: 8px; }
    .autonomy { margin-left: auto; }
    .links { display: flex; gap: 12px; }
    .empty { margin: 0; padding: 14px 18px; color: var(--sdlc-muted); }
    .card-head + .empty, .card-head + .scroll .active-run:first-child { border-top: 0; }
  `,
})
export class Overview {
  private readonly api = inject(ApiService);
  private readonly snapshot = toSignal(
    interval(INBOX_POLL_MS).pipe(
      startWith(0),
      // A refresh slower than the interval finishes before the next one starts.
      exhaustMap(() =>
        forkJoin({
          approvals: this.api.approvals('pending').pipe(catchError(() => of(null))),
          runs: this.api.runs().pipe(catchError(() => of(null))),
          repos: this.api.repositories().pipe(catchError(() => of(null))),
        }),
      ),
      scan(merge, EMPTY),
    ),
    { initialValue: EMPTY },
  );
  private readonly data = computed(() => {
    const s = this.snapshot();
    return { approvals: s.approvals ?? [], runs: s.runs ?? [], repos: s.repos ?? [] };
  });
  readonly loaded = computed(() => this.snapshot() !== EMPTY);
  readonly approvalsLoaded = computed(() => this.snapshot().approvals !== null);
  readonly failed = computed(() => this.snapshot().failed);

  readonly needs = computed(() => {
    const { approvals, runs } = this.data();
    return [...approvals]
      .sort((a, b) => b.requested_at.localeCompare(a.requested_at))
      .map((a) => {
        const r = runs.find((x) => x.id === a.run_id);
        const summary = a.summary.length > SUMMARY_MAX ? `${a.summary.slice(0, SUMMARY_MAX - 1)}…` : a.summary;
        return {
          id: a.id,
          runId: a.run_id,
          kind: KIND_LABELS[a.kind],
          context: r ? `run #${r.id} · ${r.repository_name} · ${r.launcher}` : `run #${a.run_id}`,
          waiting: elapsed(a.requested_at),
          title: r ? runTitle(r.request_text) : '',
          summary,
          action: ACTION_LABELS[a.kind],
        };
      });
  });

  readonly active = computed(() =>
    this.data()
      .runs.filter((r) => !ENDED.includes(r.status))
      .map((r) => ({
        id: r.id,
        title: runTitle(r.request_text),
        status: statusLabel(r.status),
        repo: r.repository_name,
        launcher: r.launcher,
        steps: pipelineSteps(r),
        stageText: r.current_stage ? `${r.current_stage} · ${statusLabel(r.status).toLowerCase()}` : 'queued',
        elapsed: elapsed(r.started_at ?? r.created_at),
      })),
  );

  readonly finished = computed(() =>
    this.data()
      .runs.filter((r) => ENDED.includes(r.status))
      .slice(0, FINISHED_MAX)
      .map((r) => ({
        id: r.id,
        status: r.status,
        severity: statusSeverity(r.status),
        title: runTitle(r.request_text),
        detail:
          r.status === 'FAILED' && r.error
            ? firstLine(r.error)
            : `${r.repository_name} · ${r.launcher}${r.started_at ? ` · ${elapsed(r.started_at, r.ended_at)}` : ''}`,
        prUrl: r.pr_url,
      })),
  );

  readonly repos = computed(() => {
    const { repos, runs } = this.data();
    return repos.map((p) => ({
      id: p.id,
      name: p.name,
      stack: [p.stack, p.build_tool].filter(Boolean).join(' · '),
      autonomy: p.autonomy_level,
      runs: runs.filter((r) => r.repository_id === p.id).length,
    }));
  });
}
