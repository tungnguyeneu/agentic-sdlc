import { Component, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { Badge } from 'primeng/badge';
import { catchError, interval, map, of, startWith, switchMap } from 'rxjs';

import { ApiService } from '../api/api.service';

export const INBOX_POLL_MS = 5000;

/** Layout: the top bar (with the pending-approvals count) and the routed page. */
@Component({
  selector: 'sdlc-shell',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, Badge],
  template: `
    <header class="topbar">
      <div class="bar">
        <a class="brand" routerLink="/">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
               stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <circle cx="5" cy="12" r="2.5"></circle><circle cx="19" cy="5" r="2.5"></circle>
            <circle cx="19" cy="19" r="2.5"></circle><path d="M7.5 12h4l5-5.5M11.5 12l5 5.5"></path>
          </svg>
          agentic-sdlc
        </a>
        <nav aria-label="Main" class="menu">
          <a routerLink="/" routerLinkActive="active" ariaCurrentWhenActive="page"
             [routerLinkActiveOptions]="{ exact: true }">Overview</a>
          <a routerLink="/runs" routerLinkActive="active" ariaCurrentWhenActive="page">Runs</a>
          <a routerLink="/approvals" routerLinkActive="active" ariaCurrentWhenActive="page" class="inbox">
            Approvals
            @if (pending() > 0) {
              <p-badge [value]="pending()" severity="warn" />
            }
          </a>
          <a routerLink="/repositories" routerLinkActive="active" ariaCurrentWhenActive="page">Repositories</a>
        </nav>
        <a class="button-link new-run" routerLink="/runs/new">New run</a>
      </div>
    </header>
    <main><router-outlet /></main>
  `,
  styles: `
    .topbar { background: var(--sdlc-card); border-bottom: 1px solid var(--sdlc-border); }
    .bar { max-width: 1320px; margin: 0 auto; padding: 0 24px; min-height: 56px; display: flex; flex-wrap: wrap;
           align-items: center; gap: 8px 24px; box-sizing: border-box; }
    .brand { display: flex; align-items: center; gap: 8px; font-weight: 700; font-size: 15px; text-decoration: none;
             color: var(--sdlc-text); }
    .brand svg { color: var(--sdlc-primary); }
    .menu { display: flex; flex-wrap: wrap; gap: 4px; flex: 1; }
    .menu a { display: flex; align-items: center; gap: 6px; min-height: 40px; padding: 0 12px; border-radius: 8px;
              text-decoration: none; color: var(--sdlc-text-2); box-sizing: border-box; }
    .menu a:hover { background: var(--sdlc-border-soft); }
    .menu a.active { background: var(--sdlc-primary-soft); color: var(--sdlc-primary-strong); font-weight: 600; }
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
