import { Component, computed, inject, signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { catchError, of } from 'rxjs';

import { ApiService, apiError } from '../api/api.service';
import { LAUNCHERS, Launcher, PIPELINE, RepositoryOut, RunCreate } from '../api/models';
import { APPROVAL_STAGE, expectedApprovals } from '../shared/run-view';

export const REQUEST_TEMPLATE = 'What to change:\n\nAcceptance criteria:\n1. \n2. \n\nConstraints:\n';

type LauncherChoice = 'default' | Launcher;

const LAUNCHER_HINTS: Record<LauncherChoice, string> = {
  default: 'what the control plane is set to',
  local: 'a subprocess on the host',
  docker: 'the stack image, hardened container',
};

/** Start a run: repository, request, worker; and which stages will ask you. */
@Component({
  selector: 'sdlc-new-run',
  imports: [RouterLink],
  template: `
    <div class="page">
      <div class="title">
        <h1>New run</h1>
        <span class="muted">Starts a new work item on its own branch. To change an existing PR, queue a follow-up from
          its work item.</span>
      </div>
      <div class="cols">
        <form class="card form col-main" (submit)="$event.preventDefault(); submit()">
          <fieldset>
            <legend>Repository</legend>
            <div class="choices repos">
              @for (p of repositories(); track p.id) {
                <label class="choice" [class.selected]="selectedId() === p.id" [for]="'repo-' + p.id">
                  <input type="radio" name="repo" [id]="'repo-' + p.id" [checked]="selectedId() === p.id"
                         (change)="repositoryId.set(p.id)" />
                  <span class="choice-text">
                    <span class="strong">{{ p.name }}</span>
                    <span class="small muted">{{ p.stack }}{{ p.build_tool ? ' · ' + p.build_tool : '' }} ·
                      {{ p.autonomy_level }}</span>
                  </span>
                </label>
              } @empty {
                <p class="muted">No repositories yet. <a routerLink="/repositories">Register one</a>.</p>
              }
            </div>
          </fieldset>

          <div class="field">
            <label for="branch" class="label">Base branch</label>
            <input id="branch" name="branch" class="input" [value]="baseBranch()"
                   (input)="baseBranch.set($any($event.target).value)" />
          </div>

          <div class="field">
            <div class="label-row">
              <label for="request" class="label">Request</label>
              <span class="small muted">What to change, and how to know it is done</span>
              <button type="button" class="link-button" (click)="insertTemplate()">Insert template</button>
            </div>
            <textarea id="request" name="request" rows="12" class="input mono" [value]="requestText()"
                      (input)="requestText.set($any($event.target).value)"
                      (keydown)="onKeydown($event)"></textarea>
            <span class="small muted">Numbered acceptance criteria become the plan's checklist and the tests the agent
              writes first.</span>
          </div>

          <fieldset>
            <legend>Where the worker runs</legend>
            <div class="choices">
              @for (l of launchers; track l) {
                <label class="choice" [class.selected]="launcher() === l" [for]="'launcher-' + l">
                  <input type="radio" name="launcher" [id]="'launcher-' + l" [checked]="launcher() === l"
                         (change)="launcher.set(l)" />
                  <span class="choice-text">
                    <span class="strong">{{ l === 'default' ? 'Server default' : l }}</span>
                    <span class="small muted">{{ hints[l] }}</span>
                  </span>
                </label>
              }
            </div>
          </fieldset>

          @if (error()) {
            <p class="error">{{ error() }}</p>
          }
          <div class="submit-row">
            <button type="submit" class="button-link primary-button"
                    [disabled]="busy() || selectedId() === null || !requestText().trim()">Start run</button>
            <a routerLink="/">Cancel</a>
            <span class="small muted hint">Ctrl + Enter to start</span>
          </div>
        </form>

        <aside class="card col-side" aria-labelledby="what-h">
          <h2 id="what-h">What will happen</h2>
          @if (selected(); as p) {
            <span class="small muted">{{ p.name }} · {{ p.autonomy_level }} autonomy</span>
          }
          <ol class="steps">
            @for (s of steps(); track s.stage; let i = $index) {
              <li [attr.data-stage]="s.stage">
                <span class="num">{{ i + 1 }}</span>
                <span class="stage">{{ s.stage }}</span>
                @if (s.asks) {
                  <span class="asks">asks you</span>
                }
              </li>
            }
          </ol>
          <span class="small muted">Questions and escalations can also pause a run; they appear on the Overview.</span>
        </aside>
      </div>
    </div>
  `,
  styles: `
    .title { display: flex; flex-direction: column; gap: 4px; }
    .form { display: flex; flex-direction: column; gap: 20px; }
    fieldset { border: 0; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 10px; }
    legend, .label { font-weight: 600; font-size: 15px; margin-bottom: 8px; }
    .choices { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
    .choice { display: flex; gap: 10px; align-items: flex-start; border: 1px solid #d3d8e0; border-radius: 10px;
              padding: 12px 14px; cursor: pointer; min-height: 44px; box-sizing: border-box; }
    .choice.selected { border-color: var(--sdlc-primary); background: #f5f8ff; box-shadow: 0 0 0 1px var(--sdlc-primary); }
    .choice input { margin-top: 3px; }
    .choice-text { display: flex; flex-direction: column; gap: 2px; }
    .strong { font-weight: 600; }
    .small { font-size: 13px; }
    .field { display: flex; flex-direction: column; gap: 6px; }
    .label-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 10px; }
    .label-row .label { margin: 0; }
    .input { font: inherit; border: 1px solid #d3d8e0; border-radius: 8px; padding: 10px 12px; background: #ffffff;
             color: var(--sdlc-text); }
    textarea.input { resize: vertical; line-height: 1.6; font-family: var(--sdlc-mono); font-size: 13px; }
    .link-button { margin-left: auto; font: inherit; font-size: 13px; border: 0; background: transparent;
                   color: var(--sdlc-primary); cursor: pointer; min-height: 32px; }
    .submit-row { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; padding-top: 16px;
                  border-top: 1px solid var(--sdlc-border-soft); }
    .primary-button { border: 0; cursor: pointer; font: inherit; font-weight: 600; min-height: 44px; }
    .primary-button:disabled { opacity: 0.5; cursor: not-allowed; }
    .hint { margin-left: auto; }
    aside { display: flex; flex-direction: column; gap: 10px; }
    aside h2 { font-size: 15px; }
    .steps { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
    .steps li { display: flex; align-items: center; gap: 10px; }
    .num { width: 22px; height: 22px; border-radius: 50%; background: var(--sdlc-border-soft); font-size: 11px;
           font-weight: 600; display: flex; align-items: center; justify-content: center; flex: none; }
    .stage { flex: 1; }
    .asks { background: var(--sdlc-wait-bg); color: var(--sdlc-wait-text); border-radius: 6px; padding: 1px 8px;
            font-size: 12px; font-weight: 600; }
  `,
})
export class NewRun {
  private readonly api = inject(ApiService);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  readonly repositories = toSignal(this.api.repositories().pipe(catchError(() => of([] as RepositoryOut[]))), {
    initialValue: [] as RepositoryOut[],
  });
  readonly launchers: LauncherChoice[] = ['default', ...LAUNCHERS];
  readonly hints = LAUNCHER_HINTS;
  readonly busy = signal(false);
  readonly error = signal('');
  readonly repositoryId = signal<number | null>(null);
  readonly baseBranch = signal('main');
  readonly requestText = signal('');
  readonly launcher = signal<LauncherChoice>('default');
  private readonly wanted = Number(this.route.snapshot.queryParamMap.get('repo') ?? NaN);

  /** The chosen repository: the user's pick, else the `repo` query parameter, else the only repository. */
  readonly selectedId = computed(() => {
    const repos = this.repositories();
    const picked = this.repositoryId();
    if (picked !== null) {
      return picked;
    }
    if (repos.some((p) => p.id === this.wanted)) {
      return this.wanted;
    }
    return repos.length === 1 ? repos[0].id : null;
  });
  readonly selected = computed(() => this.repositories().find((p) => p.id === this.selectedId()) ?? null);
  readonly steps = computed(() => {
    const repo = this.selected();
    const stages = repo ? new Set([...expectedApprovals(repo)].map((k) => APPROVAL_STAGE[k as keyof typeof APPROVAL_STAGE])) : new Set();
    return PIPELINE.map((stage) => ({ stage, asks: stages.has(stage) }));
  });

  insertTemplate(): void {
    if (!this.requestText().trim()) {
      this.requestText.set(REQUEST_TEMPLATE);
    }
  }

  onKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      this.submit();
    }
  }

  submit(): void {
    const repositoryId = this.selectedId();
    if (repositoryId === null || !this.requestText().trim() || this.busy()) {
      return;
    }
    this.busy.set(true);
    this.error.set('');
    const body: RunCreate = {
      repository_id: repositoryId,
      base_branch: this.baseBranch(),
      request_text: this.requestText(),
    };
    const launcher = this.launcher();
    if (launcher !== 'default') {
      body.launcher = launcher;
    }
    this.api.createRun(body).subscribe({
      next: (run) => {
        this.busy.set(false);
        void this.router.navigate(['/runs', run.id]);
      },
      error: (e: unknown) => {
        this.error.set(apiError(e));
        this.busy.set(false);
      },
    });
  }
}
