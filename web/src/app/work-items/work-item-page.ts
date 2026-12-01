import { DatePipe } from '@angular/common';
import { Component, OnInit, computed, inject, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Tag } from 'primeng/tag';
import { catchError, of } from 'rxjs';

import { ApiService, apiError } from '../api/api.service';
import { RepositoryOut, RunOut, WorkItemOut } from '../api/models';
import { FollowUpForm } from '../runs/follow-up-form';
import { MailboxPanel } from '../runs/mailbox-panel';
import { runTitle } from '../shared/run-view';
import { statusSeverity } from '../shared/status';

/** A work item: its branch, its PR, every job run on it, the mailbox and the next follow-up. */
@Component({
  selector: 'sdlc-work-item-page',
  imports: [DatePipe, RouterLink, Tag, FollowUpForm, MailboxPanel],
  template: `
    <div class="page">
      @if (item(); as w) {
        <header class="head">
          <div class="head-main">
            <span class="muted small">Work item #{{ w.id }}</span>
            <h1>{{ title() }}</h1>
            <div class="meta">
              <span>{{ repository()?.name ?? 'repository ' + w.repository_id }}</span>
              <span>branch <code>{{ w.branch ?? '(not created yet)' }}</code> from <code>{{ w.base_branch }}</code></span>
              <span>{{ w.jobs.length }} job(s)</span>
            </div>
          </div>
          @if (w.pr_url) {
            <a class="pr-link button-link secondary" [href]="w.pr_url" target="_blank" rel="noopener noreferrer">
              Pull request
            </a>
          }
        </header>

        <div class="cols">
          <section class="col-main" aria-labelledby="jobs-h">
            <h2 id="jobs-h">Jobs on this branch</h2>
            <ol class="jobs">
              @for (job of w.jobs; track job.id; let i = $index) {
                <li class="job card">
                  <div class="job-head">
                    <span class="strong">Job {{ i + 1 }} · {{ job.kind }}</span>
                    <p-tag [value]="job.status" [severity]="severity(job.status)" />
                    <span class="muted small">from {{ job.entry_stage }} · {{ job.created_at | date: 'short' }}</span>
                    <span class="runs">
                      @for (id of job.run_ids; track id) {
                        <a class="run-link" [routerLink]="['/runs', id]">Run #{{ id }}</a>
                      }
                    </span>
                  </div>
                  <pre class="text request">{{ job.request_text }}</pre>
                </li>
              }
            </ol>
            @if (canFollowUp() && latestRun(); as r) {
              <section class="card" aria-labelledby="fu-h">
                <h2 id="fu-h">Queue a follow-up job</h2>
                <p class="muted small">Runs on this branch and updates its pull request.</p>
                <sdlc-follow-up-form [run]="r" />
              </section>
            }
          </section>

          <section class="col-side card" aria-labelledby="mb-h">
            <h2 id="mb-h">Mailbox</h2>
            <p class="muted small">Messages reach the active job between stages or agent turns.</p>
            <sdlc-mailbox-panel [workItemId]="w.id" />
          </section>
        </div>
      }
      @if (error()) {
        <p class="error">{{ error() }}</p>
      }
    </div>
  `,
  styles: `
    .head { display: flex; flex-wrap: wrap; gap: 16px; align-items: flex-start; }
    .head-main { flex: 999 1 560px; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
    h1 { font-size: 1.4rem; }
    .small { font-size: 13px; }
    .strong { font-weight: 600; }
    .jobs { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 12px; }
    .job { display: flex; flex-direction: column; gap: 8px; }
    .job-head { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    .runs { margin-left: auto; display: flex; gap: 10px; }
    .request { color: var(--sdlc-text-2); }
    .col-side h2, .col-main h2 { font-size: 15px; }
    p { margin: 0; }
  `,
})
export class WorkItemPage implements OnInit {
  private readonly api = inject(ApiService);
  readonly id = input.required<string>();
  readonly item = signal<WorkItemOut | null>(null);
  readonly repository = signal<RepositoryOut | null>(null);
  readonly latestRun = signal<RunOut | null>(null);
  readonly error = signal('');
  readonly severity = statusSeverity;
  readonly title = computed(() => runTitle(this.item()?.jobs[0]?.request_text ?? ''));
  readonly canFollowUp = computed(() => ['DONE', 'FAILED'].includes(this.latestRun()?.status ?? ''));

  ngOnInit(): void {
    this.api.workItem(Number(this.id())).subscribe({
      next: (w) => {
        this.item.set(w);
        this.api
          .repository(w.repository_id)
          .pipe(catchError(() => of(null)))
          .subscribe((repo) => this.repository.set(repo));
        const runId = w.jobs.at(-1)?.run_ids.at(-1);
        if (runId !== undefined) {
          this.api
            .run(runId)
            .pipe(catchError(() => of(null)))
            .subscribe((run) => this.latestRun.set(run));
        }
      },
      error: (e: unknown) => this.error.set(apiError(e)),
    });
  }
}
