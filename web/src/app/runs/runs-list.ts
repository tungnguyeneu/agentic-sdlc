import { DatePipe } from '@angular/common';
import { Component, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { Button } from 'primeng/button';
import { TableModule } from 'primeng/table';
import { Tag } from 'primeng/tag';
import { catchError, interval, of, startWith, switchMap } from 'rxjs';

import { ApiService } from '../api/api.service';
import { RunOut } from '../api/models';
import { runTitle } from '../shared/run-view';
import { statusSeverity } from '../shared/status';

@Component({
  selector: 'sdlc-runs-list',
  imports: [RouterLink, DatePipe, Button, TableModule, Tag],
  template: `
    <div class="page">
    <div class="bar">
      <h1>Runs</h1>
      <p-button label="New run" icon="pi pi-plus" routerLink="/runs/new" />
    </div>
    <p-table [value]="runs()" size="small">
      <ng-template #header>
        <tr><th>Run</th><th>Repository</th><th>Status</th><th>Stage</th><th>Request</th><th>Created</th></tr>
      </ng-template>
      <ng-template #body let-r>
        <tr>
          <td><a [routerLink]="['/runs', r.id]">#{{ r.id }}</a></td>
          <td>{{ r.repository_name }}</td>
          <td><p-tag [value]="r.status" [severity]="severity(r.status)" /></td>
          <td>{{ r.current_stage ?? '' }}</td>
          <td class="request">{{ title(r.request_text) }}</td>
          <td>{{ r.created_at | date: 'short' }}</td>
        </tr>
      </ng-template>
      <ng-template #emptymessage><tr><td colspan="6">No runs yet.</td></tr></ng-template>
    </p-table>
    </div>
  `,
  styles: `
    .bar { display: flex; justify-content: space-between; align-items: center; }
    .request { max-width: 30rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  `,
})
export class RunsList {
  private readonly api = inject(ApiService);
  readonly severity = statusSeverity;
  readonly title = runTitle;
  readonly runs = toSignal(
    interval(5000).pipe(
      startWith(0),
      switchMap(() => this.api.runs().pipe(catchError(() => of([] as RunOut[])))),
    ),
    { initialValue: [] as RunOut[] },
  );
}
