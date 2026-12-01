import { Component, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { Badge } from 'primeng/badge';
import { catchError, interval, map, of, startWith, switchMap } from 'rxjs';

import { ApiService } from '../api/api.service';

export const INBOX_POLL_MS = 5000;

/** Layout: the menu (with the pending-approvals count) and the routed page. */
@Component({
  selector: 'sdlc-shell',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, Badge],
  template: `
    <div class="shell">
      <nav class="menu">
        <div class="brand">agentic-sdlc</div>
        <a routerLink="/runs" routerLinkActive="active">Runs</a>
        <a routerLink="/approvals" routerLinkActive="active" class="inbox">
          Approvals
          @if (pending() > 0) {
            <p-badge [value]="pending()" severity="danger" />
          }
        </a>
        <a routerLink="/repositories" routerLinkActive="active">Repositories</a>
      </nav>
      <main class="page"><router-outlet /></main>
    </div>
  `,
  styles: `
    .shell { display: flex; min-height: 100vh; }
    .menu { width: 12rem; padding: 1rem; display: flex; flex-direction: column; gap: 0.75rem;
            border-right: 1px solid var(--p-content-border-color); }
    .brand { font-weight: 600; margin-bottom: 1rem; }
    .menu a { text-decoration: none; color: inherit; display: flex; gap: 0.5rem; align-items: center; }
    .menu a.active { font-weight: 600; }
    .page { flex: 1; padding: 1.5rem; min-width: 0; }
  `,
})
export class Shell {
  private readonly api = inject(ApiService);
  readonly pending = toSignal(
    interval(INBOX_POLL_MS).pipe(
      startWith(0),
      switchMap(() => this.api.approvals('pending').pipe(catchError(() => of([])))),
      map((items) => items.length),
    ),
    { initialValue: 0 },
  );
}
