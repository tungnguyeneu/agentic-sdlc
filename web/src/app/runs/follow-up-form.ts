import { Component, computed, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { ButtonDirective } from 'primeng/button';
import { Select } from 'primeng/select';
import { Textarea } from 'primeng/textarea';

import { ApiService, apiError } from '../api/api.service';
import { FOLLOW_UP_ENTRY, FollowUpIn, LAUNCHERS, Launcher, RunOut, Stage } from '../api/models';

/** A follow-up job on the run's work item: continues its branch and PR. Offered once the run is DONE or FAILED. */
@Component({
  selector: 'sdlc-follow-up-form',
  imports: [FormsModule, ButtonDirective, Select, Textarea],
  template: `
    @if (visible()) {
      <form class="form" (ngSubmit)="submit()">
        <label for="follow-up-request">Request</label>
        <textarea pTextarea id="follow-up-request" name="request" rows="4" maxlength="20000"
                  [ngModel]="requestText()" (ngModelChange)="requestText.set($event)"></textarea>
        <label for="entry-stage">Start at</label>
        <p-select inputId="entry-stage" name="entry" [options]="entries" [ngModel]="entryStage()"
                  (ngModelChange)="entryStage.set($event)" />
        <label for="follow-up-launcher">Worker</label>
        <p-select inputId="follow-up-launcher" name="launcher" [options]="launchers" placeholder="Server default"
                  [showClear]="true" [ngModel]="launcher()" (ngModelChange)="launcher.set($event ?? null)" />
        @if (error()) {
          <p class="error">{{ error() }}</p>
        }
        <button pButton type="submit" class="follow-up" [disabled]="busy() || !requestText().trim()">
          Start follow-up job
        </button>
      </form>
    }
  `,
  styles: `
    .form { display: flex; flex-direction: column; gap: 0.5rem; max-width: 40rem; }
    .error { color: var(--p-red-600); }
  `,
})
export class FollowUpForm {
  private readonly api = inject(ApiService);
  private readonly router = inject(Router);
  readonly run = input.required<RunOut>();
  readonly entries = [...FOLLOW_UP_ENTRY];
  readonly requestText = signal('');
  readonly entryStage = signal<Stage>('plan');
  readonly launchers = [...LAUNCHERS];
  readonly launcher = signal<Launcher | null>(null);
  readonly busy = signal(false);
  readonly error = signal('');
  readonly visible = computed(() => ['DONE', 'FAILED'].includes(this.run().status));

  submit(): void {
    if (this.busy() || !this.requestText().trim()) {
      return;
    }
    this.busy.set(true);
    this.error.set('');
    const body: FollowUpIn = { request_text: this.requestText(), entry_stage: this.entryStage() };
    const launcher = this.launcher();
    if (launcher !== null) {
      body.launcher = launcher;
    }
    this.api.createFollowUp(this.run().work_item_id, body).subscribe({
      next: (created) => void this.router.navigate(['/runs', created.id]),
      error: (e: unknown) => {
        this.error.set(apiError(e));
        this.busy.set(false);
      },
    });
  }
}
