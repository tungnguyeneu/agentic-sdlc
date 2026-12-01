import { DatePipe } from '@angular/common';
import { Component, OnInit, inject, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { TableModule } from 'primeng/table';
import { Tag } from 'primeng/tag';

import { ApiService, apiError } from '../api/api.service';
import { WorkItemOut } from '../api/models';
import { statusSeverity } from '../shared/status';

/** A work item: its branch, its PR and every job run on it. */
@Component({
  selector: 'sdlc-work-item-page',
  imports: [DatePipe, RouterLink, TableModule, Tag],
  template: `
    @if (item(); as w) {
      <h2>Work item {{ w.id }}</h2>
      <div class="meta">
        <span>branch <code>{{ w.branch }}</code> from <code>{{ w.base_branch }}</code></span>
        @if (w.pr_url) {
          <a class="pr-link" [href]="w.pr_url" target="_blank" rel="noopener noreferrer">Pull request</a>
        }
      </div>
      <h3>Jobs</h3>
      <p-table [value]="w.jobs" size="small">
        <ng-template #header>
          <tr><th>Job</th><th>Kind</th><th>Status</th><th>Request</th><th>Start</th><th>Created</th><th>Runs</th></tr>
        </ng-template>
        <ng-template #body let-job let-i="rowIndex">
          <tr class="job">
            <td>{{ i + 1 }}</td>
            <td>{{ job.kind }}</td>
            <td><p-tag [value]="job.status" [severity]="severity(job.status)" /></td>
            <td><pre class="text">{{ job.request_text }}</pre></td>
            <td>{{ job.entry_stage }}</td>
            <td>{{ job.created_at | date: 'short' }}</td>
            <td>
              @for (id of job.run_ids; track id) {
                <a class="run-link" [routerLink]="['/runs', id]">Run {{ id }}</a>
              }
            </td>
          </tr>
        </ng-template>
      </p-table>
    }
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
  `,
  styles: `
    .meta { display: flex; gap: 1.5rem; color: var(--p-text-muted-color); }
    pre { margin: 0; white-space: pre-wrap; word-break: break-word; }
    .run-link { margin-right: 0.5rem; }
    .error { color: var(--p-red-600); }
  `,
})
export class WorkItemPage implements OnInit {
  private readonly api = inject(ApiService);
  readonly id = input.required<string>();
  readonly item = signal<WorkItemOut | null>(null);
  readonly error = signal('');
  readonly severity = statusSeverity;

  ngOnInit(): void {
    this.api.workItem(Number(this.id())).subscribe({
      next: (w) => this.item.set(w),
      error: (e: unknown) => this.error.set(apiError(e)),
    });
  }
}
