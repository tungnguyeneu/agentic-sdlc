import { Component, inject, signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { Button } from 'primeng/button';
import { InputText } from 'primeng/inputtext';
import { Select } from 'primeng/select';
import { Textarea } from 'primeng/textarea';
import { catchError, of } from 'rxjs';

import { ApiService, apiError } from '../api/api.service';
import { LAUNCHERS, Launcher, RepositoryOut, RunCreate } from '../api/models';

@Component({
  selector: 'sdlc-new-run',
  imports: [FormsModule, Button, InputText, Select, Textarea],
  template: `
    <h2>New run</h2>
    <form class="form" (ngSubmit)="submit()">
      <label for="repo">Repository</label>
      <p-select inputId="repo" name="repo" [options]="repositories()" optionLabel="name" optionValue="id"
                [(ngModel)]="repositoryId" placeholder="Choose a repository" />
      <label for="branch">Base branch</label>
      <input pInputText id="branch" name="branch" [(ngModel)]="baseBranch" />
      <label for="request">Request</label>
      <textarea pTextarea id="request" name="request" rows="8" [(ngModel)]="requestText"></textarea>
      <label for="launcher">Worker</label>
      <p-select inputId="launcher" name="launcher" [options]="launchers" [(ngModel)]="launcher"
                placeholder="Server default" [showClear]="true" />
      @if (error()) {
        <p class="error">{{ error() }}</p>
      }
      <p-button type="submit" label="Start run" [disabled]="busy() || !repositoryId || !requestText.trim()" />
    </form>
  `,
  styles: `
    .form { display: flex; flex-direction: column; gap: 0.5rem; max-width: 40rem; }
    .error { color: var(--p-red-600); }
  `,
})
export class NewRun {
  private readonly api = inject(ApiService);
  private readonly router = inject(Router);
  readonly repositories = toSignal(this.api.repositories().pipe(catchError(() => of([] as RepositoryOut[]))), {
    initialValue: [] as RepositoryOut[],
  });
  readonly busy = signal(false);
  readonly error = signal('');
  repositoryId: number | null = null;
  baseBranch = 'main';
  requestText = '';
  readonly launchers = [...LAUNCHERS];
  launcher: Launcher | null = null;

  submit(): void {
    if (this.repositoryId === null) {
      return;
    }
    this.busy.set(true);
    const body: RunCreate = {
      repository_id: this.repositoryId,
      base_branch: this.baseBranch,
      request_text: this.requestText,
    };
    if (this.launcher !== null) {
      body.launcher = this.launcher;
    }
    this.api
      .createRun(body)
      .subscribe({
        next: (run) => void this.router.navigate(['/runs', run.id]),
        error: (e: unknown) => {
          this.error.set(apiError(e));
          this.busy.set(false);
        },
      });
  }
}
