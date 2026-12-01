import { DatePipe } from '@angular/common';
import { Component, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { TableModule } from 'primeng/table';
import { Tag } from 'primeng/tag';
import { catchError, interval, of, startWith, switchMap } from 'rxjs';

import { ApiService } from '../api/api.service';
import { ApprovalOut } from '../api/models';
import { KIND_LABELS } from './approval-page';

@Component({
  selector: 'sdlc-inbox',
  imports: [DatePipe, RouterLink, TableModule, Tag],
  template: `
    <div class="page">
    <h1>Pending approvals</h1>
    <p-table [value]="pending()" size="small">
      <ng-template #header>
        <tr><th>Request</th><th>Run</th><th>Stage</th><th>Summary</th><th>Requested</th><th>Expires</th></tr>
      </ng-template>
      <ng-template #body let-a>
        <tr>
          <td><a [routerLink]="['/approvals', a.id]"><p-tag [value]="label(a)" severity="warn" /></a></td>
          <td><a [routerLink]="['/runs', a.run_id]">#{{ a.run_id }}</a></td>
          <td>{{ a.stage }}</td>
          <td class="summary">{{ a.summary }}</td>
          <td>{{ a.requested_at | date: 'short' }}</td>
          <td>{{ a.expires_at | date: 'short' }}</td>
        </tr>
      </ng-template>
      <ng-template #emptymessage><tr><td colspan="6">Nothing waits for you.</td></tr></ng-template>
    </p-table>
    </div>
  `,
  styles: `.summary { max-width: 30rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }`,
})
export class Inbox {
  private readonly api = inject(ApiService);
  label(a: ApprovalOut): string {
    return KIND_LABELS[a.kind];
  }

  readonly pending = toSignal(
    interval(5000).pipe(
      startWith(0),
      switchMap(() => this.api.approvals('pending').pipe(catchError(() => of([] as ApprovalOut[])))),
    ),
    { initialValue: [] as ApprovalOut[] },
  );
}
