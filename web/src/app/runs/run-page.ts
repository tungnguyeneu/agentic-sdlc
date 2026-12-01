import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, DestroyRef, OnInit, computed, inject, input, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { ConfirmationService } from 'primeng/api';
import { Button } from 'primeng/button';
import { ConfirmDialog } from 'primeng/confirmdialog';
import { Dialog } from 'primeng/dialog';
import { TableModule } from 'primeng/table';
import { Tag } from 'primeng/tag';

import { ApiService, apiError } from '../api/api.service';
import { ArtifactOut, CANCELLABLE, LogLine, RunOut } from '../api/models';
import { RUN_EVENTS } from '../api/run-events';
import { ArtifactViewer } from '../shared/artifact-viewer';
import { statusSeverity } from '../shared/status';
import { FollowUpForm } from './follow-up-form';
import { MailboxPanel } from './mailbox-panel';
import { timelineRows } from './timeline';

export const MAX_LOG_LINES = 5000;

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
      <header class="head">
        <h2>Run {{ r.id }} <p-tag [value]="r.status" [severity]="severity(r.status)" /></h2>
        <div class="meta">
          <span>{{ r.repository_name }}</span>
          <span>branch <code>{{ r.run_branch }}</code></span>
          <span class="launcher">worker: {{ r.launcher }}</span>
          <a class="work-item-link" [routerLink]="['/work-items', r.work_item_id]">
            work item {{ r.work_item_id }} ({{ r.job_kind }} job)
          </a>
          @if (r.current_stage) {
            <span>stage {{ r.current_stage }}</span>
          }
        </div>
        <pre class="text request">{{ r.request_text }}</pre>
        @if (r.error) {
          <p class="error">{{ r.error }}</p>
        }
        <div class="actions">
          @if (r.pending_approval_id) {
            <a class="approval-link" [routerLink]="['/approvals', r.pending_approval_id]">Open pending approval</a>
          }
          @if (r.pr_url) {
            <a class="pr-link" [href]="r.pr_url" target="_blank" rel="noopener noreferrer">Pull request</a>
          }
          @if (cancellable()) {
            <p-button class="cancel" label="Cancel run" severity="danger" [text]="true" (onClick)="cancel()" />
          }
        </div>
        @if (message()) {
          <p class="error">{{ message() }}</p>
        }
      </header>

      <h3>Mailbox</h3>
      <sdlc-mailbox-panel [workItemId]="r.work_item_id" [refresh]="runEvents()" />

      @if (followUpAllowed()) {
        <h3>Follow-up job</h3>
        <sdlc-follow-up-form [run]="r" />
      }

      <h3>Stages</h3>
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

      <h3>Logs</h3>
      <div class="logs" #logBox (scroll)="onScroll(logBox)">
        @for (line of logs(); track line.id) {
          <div class="line" [class]="line.level">
            <span class="ts">{{ line.ts | date: 'HH:mm:ss' }}</span>
            <span class="stage">{{ line.stage ?? '-' }}</span>
            <span class="txt">{{ line.text }}</span>
          </div>
        }
      </div>

      <h3>Artifacts</h3>
      <p-table [value]="artifacts()" size="small">
        <ng-template #header><tr><th>Name</th><th>Version</th><th>Created</th></tr></ng-template>
        <ng-template #body let-a>
          <tr>
            <td><a href="" class="artifact-link" (click)="$event.preventDefault(); open(a)">{{ a.name }}</a></td>
            <td>{{ a.version }}</td>
            <td>{{ a.created_at | date: 'short' }}</td>
          </tr>
        </ng-template>
      </p-table>
      <p-dialog [header]="viewing()?.name ?? ''" [visible]="viewing() !== null" (visibleChange)="viewing.set(null)"
                [modal]="true" [style]="{ width: '80vw' }">
        @if (viewing(); as v) {
          <sdlc-artifact-viewer [runId]="r.id" [name]="v.name" [version]="v.version" />
        }
      </p-dialog>
    }
  `,
  styles: `
    .head h2 { display: flex; gap: 0.75rem; align-items: center; }
    .meta { display: flex; gap: 1.5rem; color: var(--p-text-muted-color); }
    .actions { display: flex; gap: 1rem; align-items: center; margin: 0.5rem 0; }
    .logs { height: 22rem; overflow: auto; font-family: monospace; font-size: 0.8rem;
            border: 1px solid var(--p-content-border-color); padding: 0.5rem; }
    .line { display: flex; gap: 0.75rem; white-space: pre-wrap; word-break: break-word; }
    .line.warning { color: var(--p-orange-600); }
    .line.error { color: var(--p-red-600); }
    .ts, .stage { color: var(--p-text-muted-color); flex: none; }
    .error { color: var(--p-red-600); }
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
  // A paused run is cancelled through its work item's mailbox: the paused worker settles its messages and stops.
  readonly cancellable = computed(() => {
    const status = this.run()?.status ?? 'DONE';
    return CANCELLABLE.includes(status) || status === 'PAUSED';
  });
  readonly followUpAllowed = computed(() => ['DONE', 'FAILED'].includes(this.run()?.status ?? ''));
  /** Counts run events other than log lines: the mailbox reloads on each. */
  readonly runEvents = signal(0);
  readonly severity = statusSeverity;
  private atBottom = true;

  ngOnInit(): void {
    const runId = Number(this.id());
    this.reload(runId);
    this.events(runId)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((event) => {
        if (event.kind === 'log') {
          this.logs.update((lines) => [...lines, event.line].slice(-MAX_LOG_LINES));
          this.scrollSoon();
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

  onScroll(box: HTMLElement): void {
    this.atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 8;
  }

  private scrollSoon(): void {
    if (!this.atBottom) {
      return;
    }
    queueMicrotask(() => {
      const box = document.querySelector('.logs');
      if (box) {
        box.scrollTop = box.scrollHeight;
      }
    });
  }
}
