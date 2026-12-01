import { HttpErrorResponse } from '@angular/common/http';
import { Component, computed, effect, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Button } from 'primeng/button';
import { RadioButton } from 'primeng/radiobutton';
import { Textarea } from 'primeng/textarea';

import { ApiService, apiError } from '../api/api.service';
import { ApprovalOut, Decision, InlineCommentIn, Stage } from '../api/models';
import { DecisionError, OPTION_LABELS, buildDecision, needsReentry, reentryChoices } from './decision';

export const STALE_MESSAGE = 'This request was already decided or expired';

/** The options the worker offered, the re-entry choice, the comment and (for questions) the answer. */
@Component({
  selector: 'sdlc-decision-form',
  imports: [FormsModule, Button, RadioButton, Textarea],
  template: `
    @let a = approval();
    @if (a.kind === 'question') {
      <p class="question"><strong>Question:</strong> {{ a.question }}</p>
      @if (a.choices.length) {
        <div class="choices">
          @for (choice of a.choices; track choice) {
            <p-button [label]="choice" [outlined]="true" size="small" (onClick)="answer = choice" />
          }
        </div>
      }
      <label for="answer">Answer</label>
      <textarea pTextarea id="answer" class="answer" rows="3" [(ngModel)]="answer"></textarea>
    }
    @if (reentryOption(); as option) {
      <fieldset class="reentry">
        <legend>Re-entry stage ({{ labels[option] }})</legend>
        @for (stage of choices(); track stage) {
          <span class="choice">
            <p-radiobutton [inputId]="'re-' + stage" name="reentry" [value]="stage" [(ngModel)]="reentry" />
            <label [for]="'re-' + stage">{{ stage }}</label>
          </span>
        }
      </fieldset>
    }
    <label for="comment">Comment</label>
    <textarea pTextarea id="comment" class="comment" rows="4" [(ngModel)]="comment"></textarea>
    @if (comments().length) {
      <p class="muted">{{ comments().length }} inline comment(s) will be sent with a change request or retry.</p>
    }
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    <div class="buttons">
      @for (option of buttons(); track option) {
        <p-button [label]="labels[option]" [disabled]="busy()" [severity]="severity(option)" (onClick)="submit(option)" />
      }
    </div>
  `,
  styles: `
    :host { display: flex; flex-direction: column; gap: 0.5rem; max-width: 48rem; }
    .choices, .buttons { display: flex; gap: 0.5rem; flex-wrap: wrap; }
    .reentry { display: flex; gap: 1rem; border: 1px solid var(--p-content-border-color); }
    .choice { display: flex; gap: 0.25rem; align-items: center; }
    .muted { color: var(--p-text-muted-color); }
    .error { color: var(--p-red-600); }
  `,
})
export class DecisionFormComponent {
  private readonly api = inject(ApiService);
  readonly approval = input.required<ApprovalOut>();
  readonly comments = input<InlineCommentIn[]>([]);
  readonly decided = output<ApprovalOut>();
  readonly stale = output<void>();
  /** Set by the plan review before it submits `edit`. */
  readonly planToSend = signal<unknown>(null);
  readonly busy = signal(false);
  readonly error = signal('');
  readonly labels = OPTION_LABELS;
  readonly buttons = computed(() => this.approval().options.filter((o) => o !== 'edit'));
  readonly reentryOption = computed(() => this.approval().options.find((o) => needsReentry(o)) ?? null);
  readonly choices = computed(() => {
    const option = this.reentryOption();
    return option ? reentryChoices(this.approval(), option) : [];
  });
  comment = '';
  answer = '';
  reentry: Stage | null = null;

  constructor() {
    effect(() => {
      this.reentry = this.approval().suggested_reentry;
    });
  }

  severity(option: Decision): 'danger' | 'secondary' | undefined {
    if (option === 'reject' || option === 'abort') {
      return 'danger';
    }
    return option === 'approve' || option === 'answer' || option === 'resume' ? undefined : 'secondary';
  }

  submit(option: Decision): void {
    if (this.busy()) {
      return; // one decision per click, however fast the clicks
    }
    this.error.set('');
    let body;
    try {
      body = buildDecision(
        this.approval(),
        option,
        { comment: this.comment, reentry: this.reentry, answer: this.answer, plan: this.planToSend() },
        this.comments(),
      );
    } catch (e) {
      if (e instanceof DecisionError) {
        this.error.set(e.message);
        return;
      }
      throw e;
    }
    this.busy.set(true);
    this.api.decide(this.approval().id, body).subscribe({
      next: (result) => {
        this.busy.set(false);
        this.decided.emit(result);
      },
      error: (e: unknown) => {
        this.busy.set(false);
        if (e instanceof HttpErrorResponse && e.status === 409) {
          this.error.set(STALE_MESSAGE);
          this.stale.emit();
        } else {
          this.error.set(apiError(e));
        }
      },
    });
  }
}
