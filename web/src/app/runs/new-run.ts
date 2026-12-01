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
import { RepositoryOut } from '../api/models';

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

  submit(): void {
    if (this.repositoryId === null) {
      return;
    }
    this.busy.set(true);
    this.api
      .createRun({ repository_id: this.repositoryId, base_branch: this.baseBranch, request_text: this.requestText })
      .subscribe({
        next: (run) => void this.router.navigate(['/runs', run.id]),
        error: (e: unknown) => {
          this.error.set(apiError(e));
          this.busy.set(false);
        },
      });
  }
}
