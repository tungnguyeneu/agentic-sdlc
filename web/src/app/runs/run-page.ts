import { DatePipe, DecimalPipe } from '@angular/common';
import {
  Component,
  DestroyRef,
  ElementRef,
  OnInit,
  afterRenderEffect,
  computed,
  inject,
  input,
  signal,
  viewChild,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { ConfirmationService } from 'primeng/api';
import { Button } from 'primeng/button';
import { ConfirmDialog } from 'primeng/confirmdialog';
import { Dialog } from 'primeng/dialog';
import { TableModule } from 'primeng/table';
import { Tag } from 'primeng/tag';
import { interval } from 'rxjs';

import { ApiService, apiError } from '../api/api.service';
import { ArtifactOut, CANCELLABLE, ENDED, LogLine, PIPELINE, RunOut, Stage } from '../api/models';
import { RUN_EVENTS } from '../api/run-events';
import { ArtifactViewer } from '../shared/artifact-viewer';
import { StepState, elapsed, pipelineSteps, runTitle } from '../shared/run-view';
import { statusSeverity } from '../shared/status';
import { FollowUpForm } from './follow-up-form';
import { MailboxPanel } from './mailbox-panel';
import { timelineRows } from './timeline';

export const MAX_LOG_LINES = 5000;
/** How often the durations of a live run move on. */
const CLOCK_MS = 15_000;
/** How long after a wheel, touch, click or key in the log box a scroll counts as the user's. */
const USER_SCROLL_MS = 1500;

const STATE_LABELS: Record<StepState, string> = {
  passed: 'passed',
  failed: 'failed',
  running: 'running',
  waiting: 'waiting for you',
  todo: 'not yet run',
};

@Component({
  selector: 'sdlc-run-page',
  imports: [
    RouterLink,
    DatePipe,
    DecimalPipe,
    Button,
    ConfirmDialog,
    Dialog,
    TableModule,
    Tag,
    ArtifactViewer,
    FollowUpForm,
    MailboxPanel,
  ],
  template: `
    <p-confirmdialog />
    @if (run(); as r) {
      <div class="page">
        <nav aria-label="Breadcrumb" class="crumbs">
          <a routerLink="/runs">Runs</a><span aria-hidden="true">/</span>
          <a class="work-item-link" [routerLink]="['/work-items', r.work_item_id]">Work item #{{ r.work_item_id }}</a>
          <span aria-hidden="true">/</span><span>Run #{{ r.id }}</span>
        </nav>

        <header class="head">
          <div class="head-main">
            <h1>{{ title() }} <p-tag [value]="r.status" [severity]="severity(r.status)" /></h1>
            <div class="meta">
              <span class="mono">#{{ r.id }}</span>
              <span>{{ r.repository_name }}</span>
              @if (r.run_branch) {
                <span class="mono">{{ r.run_branch }}</span>
              }
              <span class="launcher">worker: {{ r.launcher }}</span>
              <span>{{ r.job_kind }} job</span>
              <span>started {{ (r.started_at ?? r.created_at) | date: 'HH:mm' }} · {{ duration() }}</span>
            </div>
          </div>
          <div class="actions">
            @if (r.pr_url) {
              <a class="pr-link button-link secondary" [href]="r.pr_url" target="_blank" rel="noopener noreferrer">
                Pull request
              </a>
            }
            @if (cancellable()) {
              <p-button class="cancel" label="Cancel run" severity="danger" [outlined]="true" (onClick)="cancel()" />
            }
          </div>
        </header>

        @if (r.pending_approval_id) {
          <div class="approval-banner" role="status">
            <div class="banner-text">
              <strong>A human decision is waiting for you</strong>
              <span>The run is paused until you decide.</span>
            </div>
            <a class="approval-link button-link" [routerLink]="['/approvals', r.pending_approval_id]">
              Open pending approval
            </a>
          </div>
        }
        @if (r.error) {
          <p class="error-box" role="alert">{{ r.error }}</p>
        }
        @if (message()) {
          <p class="error">{{ message() }}</p>
        }

        <section aria-label="Pipeline" class="card stepper-card">
          <ol class="stepper">
            @for (s of steps(); track s.stage) {
              <li class="step" [class]="'step ' + s.stage + ' ' + s.state">
                <span class="step-head"><span class="dot" aria-hidden="true"></span>{{ s.stage }}</span>
                <span class="step-state">{{ stateLabels[s.state] }}@if (s.attempts > 1) { · attempt {{ s.attempts }}}</span>
                <span class="step-summary">{{ s.summary }}</span>
                <span class="step-time">{{ s.duration }}</span>
              </li>
            }
          </ol>
          <details class="attempts">
            <summary>All attempts</summary>
            <p-table [value]="rows()" size="small">
              <ng-template #header>
                <tr><th>Stage</th><th>Attempt</th><th>Status</th><th>Summary</th><th>Tokens</th><th>Cost</th></tr>
              </ng-template>
              <ng-template #body let-row>
                <tr>
                  <td>{{ row.stage }}</td>
                  <td>{{ row.attempt }}</td>
                  <td><p-tag [value]="row.status" [severity]="row.status === 'passed' ? 'success' : row.status === 'failed' ? 'danger' : 'info'" /></td>
                  <td><pre class="text">{{ row.summary }}</pre></td>
                  <td>{{ row.tokens ?? '' }}</td>
                  <td>{{ row.cost === null ? '' : (row.cost | number: '1.2-4') }}</td>
                </tr>
              </ng-template>
            </p-table>
          </details>
        </section>

        <div class="cols">
          <section aria-labelledby="log-h" class="log-panel col-main">
            <div class="log-bar">
              <h2 id="log-h">Live log</h2>
              <div class="filters" role="group" aria-label="Log filter">
                @for (f of filters(); track f) {
                  <button type="button" [attr.aria-pressed]="filter() === f" (click)="filter.set(f)">{{ filterLabel(f) }}</button>
                }
              </div>
              <label class="follow"><input id="follow" type="checkbox" [checked]="follow()"
                     (change)="setFollow($any($event.target).checked)" /> Follow</label>
            </div>
            <div class="logs" #logBox tabindex="0" aria-label="Log lines" (scroll)="onScroll(logBox)" (wheel)="userInput()"
                 (touchmove)="userInput()" (mousedown)="userInput()" (keydown)="userInput()">
              @for (line of visibleLogs(); track line.id) {
                <div class="line" [class]="'line ' + line.level">
                  <span class="ts">{{ line.ts | date: 'HH:mm:ss' }}</span>
                  <span class="stage">{{ line.stage ?? '-' }}</span>
                  <span class="txt">{{ line.text }}</span>
                </div>
              } @empty {
                <div class="no-lines">No log lines yet.</div>
              }
            </div>
          </section>

          <aside class="col-side">
            <section class="card" aria-labelledby="req-h">
              <h2 id="req-h">Request</h2>
              <pre class="text request">{{ r.request_text }}</pre>
            </section>
            <section class="card" aria-labelledby="art-h">
              <h2 id="art-h">Artifacts</h2>
              <ul class="artifacts">
                @for (a of artifacts(); track a.name + a.version) {
                  <li><a href="" class="artifact-link" (click)="$event.preventDefault(); open(a)">{{ a.name }}</a>
                    <span class="muted"> v{{ a.version }}</span></li>
                } @empty {
                  <li class="muted">None yet.</li>
                }
              </ul>
            </section>
            <section class="card" aria-labelledby="mail-h">
              <h2 id="mail-h">Mailbox</h2>
              <sdlc-mailbox-panel [workItemId]="r.work_item_id" [refresh]="runEvents()" />
            </section>
            @if (followUpAllowed()) {
              <section class="card" aria-labelledby="fu-h">
                <h2 id="fu-h">Follow-up job</h2>
                <sdlc-follow-up-form [run]="r" />
              </section>
            }
          </aside>
        </div>
      </div>
      <p-dialog [header]="viewing()?.name ?? ''" [visible]="viewing() !== null" (visibleChange)="viewing.set(null)"
                [modal]="true" [style]="{ width: '80vw' }">
        @if (viewing(); as v) {
          <sdlc-artifact-viewer [runId]="r.id" [name]="v.name" [version]="v.version" />
        }
      </p-dialog>
    }
  `,
  styles: `
    .crumbs { display: flex; gap: 6px; font-size: 13px; color: var(--sdlc-muted); }
    .head { display: flex; flex-wrap: wrap; gap: 16px; align-items: flex-start; }
    .head-main { flex: 999 1 560px; min-width: 0; display: flex; flex-direction: column; gap: 8px; }
    .head h1 { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; font-size: 1.4rem; }
    .actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
    .approval-banner { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; padding: 14px 18px;
                       background: #fffbeb; border: 1px solid var(--sdlc-wait-border); border-radius: var(--sdlc-radius);
                       color: #78350f; }
    .banner-text { flex: 1; min-width: 240px; display: flex; flex-direction: column; }
    .error-box { margin: 0; padding: 12px 16px; border-radius: var(--sdlc-radius); background: var(--sdlc-fail-bg);
                 color: var(--sdlc-fail-text); white-space: pre-wrap; word-break: break-word; }
    .stepper-card { overflow-x: auto; display: flex; flex-direction: column; gap: 10px; }
    .stepper { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; min-width: 940px;
               grid-template-columns: repeat(9, minmax(100px, 1fr)); }
    .step { display: flex; flex-direction: column; gap: 4px; padding: 10px; border-radius: 10px;
            background: var(--sdlc-ground); border: 1px solid var(--sdlc-border); }
    .step-head { display: flex; align-items: center; gap: 6px; font-weight: 600; }
    .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--sdlc-seg-todo); flex: none; }
    .step-state, .step-time { font-size: 12px; color: var(--sdlc-muted); }
    .step-summary { font-size: 12px; color: var(--sdlc-text-2); word-break: break-word; }
    .step.passed { background: #f3faf5; border-color: #cde9d6; } .step.passed .dot { background: var(--sdlc-seg-passed); }
    .step.running { background: #f5f8ff; border-color: #c9d6fb; } .step.running .dot { background: var(--sdlc-seg-running); }
    .step.waiting { background: #fffbeb; border-color: var(--sdlc-wait-border); } .step.waiting .dot { background: var(--sdlc-seg-waiting); }
    .step.failed { background: #fef5f5; border-color: #f1c4c4; } .step.failed .dot { background: var(--sdlc-seg-failed); }
    .attempts summary { cursor: pointer; color: var(--sdlc-text-2); }
    .log-panel { background: #0f1420; color: #d7deea; border-radius: var(--sdlc-radius); overflow: hidden; gap: 0; }
    .log-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 10px 14px;
               border-bottom: 1px solid #263044; }
    .log-bar h2 { color: #ffffff; font-size: 14px; margin-right: 8px; }
    .filters { display: flex; flex-wrap: wrap; gap: 4px; }
    .filters button { font: inherit; font-size: 12px; background: transparent; color: #aeb8c9; border: 0;
                      border-radius: 6px; padding: 4px 10px; min-height: 28px; cursor: pointer; }
    .filters button[aria-pressed='true'] { background: #263044; color: #ffffff; }
    .follow { margin-left: auto; display: flex; gap: 6px; align-items: center; font-size: 12px; color: #aeb8c9; }
    .logs { height: 32rem; overflow: auto; font-family: var(--sdlc-mono); font-size: 12.5px; line-height: 1.6;
            padding: 10px 14px; }
    .line { display: grid; grid-template-columns: 64px 80px minmax(0, 1fr); gap: 10px; }
    .txt { white-space: pre-wrap; word-break: break-word; }
    .ts { color: #7f8aa0; } .stage { color: #8fb0ff; }
    .line.warning .txt { color: #f6c177; } .line.error .txt { color: #ff9b9b; }
    .no-lines { color: #7f8aa0; }
    .col-side h2 { font-size: 15px; margin-bottom: 8px; }
    .artifacts { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
  `,
})
export class RunPage implements OnInit {
  private readonly api = inject(ApiService);
  private readonly events = inject(RUN_EVENTS);
  private readonly confirm = inject(ConfirmationService);
  private readonly destroyRef = inject(DestroyRef);
  readonly id = input.required<string>();
  readonly run = signal<RunOut | null>(null);
  readonly logs = signal<LogLine[]>([]);
  readonly artifacts = signal<ArtifactOut[]>([]);
  readonly viewing = signal<ArtifactOut | null>(null);
  readonly message = signal('');
  readonly rows = computed(() => timelineRows(this.run()?.stages ?? []));
  readonly steps = computed(() => {
    const r = this.run();
    return r ? pipelineSteps(r, this.now()) : [];
  });
  readonly title = computed(() => runTitle(this.run()?.request_text ?? ''));
  readonly duration = computed(() => {
    const r = this.run();
    return r ? elapsed(r.started_at ?? r.created_at, r.ended_at, this.now()) : '';
  });
  readonly stateLabels = STATE_LABELS;
  /** `all`, `warnings`, or a stage name. */
  readonly filter = signal<string>('all');
  readonly follow = signal(true);
  readonly filters = computed(() => {
    const stages = new Set(this.logs().map((l) => l.stage).filter((s): s is Stage => s !== null));
    return ['all', ...PIPELINE.filter((s) => stages.has(s)), 'warnings'];
  });
  readonly visibleLogs = computed(() => {
    const f = this.filter();
    const lines = this.logs();
    if (f === 'all') {
      return lines;
    }
    if (f === 'warnings') {
      return lines.filter((l) => l.level === 'warning' || l.level === 'error');
    }
    return lines.filter((l) => l.stage === f);
  });
  // A paused run is cancelled through its work item's mailbox: the paused worker settles its messages and stops.
  readonly cancellable = computed(() => {
    const status = this.run()?.status ?? 'DONE';
    return CANCELLABLE.includes(status) || status === 'PAUSED';
  });
  readonly followUpAllowed = computed(() => ['DONE', 'FAILED'].includes(this.run()?.status ?? ''));
  /** Counts run events other than log lines: the mailbox reloads on each. */
  readonly runEvents = signal(0);
  readonly severity = statusSeverity;
  /** The clock the durations read; ticks while the run is live. */
  readonly now = signal(new Date());

  private readonly logBox = viewChild<ElementRef<HTMLElement>>('logBox');
  /** When the user last touched the log box: only their scrolling turns Follow off, never the page's own. */
  private lastUserInput = 0;

  constructor() {
    // After the new lines are rendered, keep the box at the bottom while Follow is on.
    afterRenderEffect(() => {
      this.visibleLogs();
      const box = this.logBox()?.nativeElement;
      if (box && this.follow()) {
        box.scrollTop = box.scrollHeight;
      }
    });
  }

  ngOnInit(): void {
    const runId = Number(this.id());
    this.reload(runId);
    interval(CLOCK_MS)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => {
        if (!ENDED.includes(this.run()?.status ?? 'DONE')) {
          this.now.set(new Date());
        }
      });
    this.events(runId)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((event) => {
        if (event.kind === 'log') {
          this.logs.update((lines) => [...lines, event.line].slice(-MAX_LOG_LINES));
        } else {
          this.reload(runId);
          this.runEvents.update((n) => n + 1);
        }
      });
  }

  reload(runId: number): void {
    this.api.run(runId).subscribe({ next: (r) => this.run.set(r), error: (e: unknown) => this.message.set(apiError(e)) });
    this.api.artifacts(runId).subscribe({ next: (a) => this.artifacts.set(a), error: () => undefined });
  }

  open(artifact: ArtifactOut): void {
    this.viewing.set(artifact);
  }

  cancel(): void {
    const runId = Number(this.id());
    const current = this.run();
    this.confirm.confirm({
      message: 'Cancel this run? A waiting worker stops.',
      accept: () => {
        if (current?.status === 'PAUSED') {
          this.api.postMessage(current.work_item_id, { type: 'cancel', body: '' }).subscribe({
            error: (e: unknown) => this.message.set(apiError(e)),
          });
          return;
        }
        this.api.cancelRun(runId).subscribe({
          next: (r) => this.run.set(r),
          error: (e: unknown) => this.message.set(apiError(e)),
        });
      },
    });
  }

  filterLabel(f: string): string {
    return f === 'all' ? 'All' : f === 'warnings' ? 'Warnings' : f;
  }

  userInput(): void {
    this.lastUserInput = Date.now();
  }

  /** The user scrolling up stops following new lines; reaching the bottom again resumes. A scroll the page makes
   * itself (to the bottom, just before a new line renders) never turns Follow off. */
  onScroll(box: HTMLElement): void {
    if (box.scrollTop + box.clientHeight >= box.scrollHeight - 8) {
      this.follow.set(true);
    } else if (Date.now() - this.lastUserInput < USER_SCROLL_MS) {
      this.follow.set(false);
    }
  }

  setFollow(on: boolean): void {
    this.follow.set(on);
  }
}
