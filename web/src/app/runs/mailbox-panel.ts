import { DatePipe } from '@angular/common';
import { Component, computed, effect, inject, input, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ButtonDirective } from 'primeng/button';
import { Select } from 'primeng/select';
import { Tag } from 'primeng/tag';
import { Textarea } from 'primeng/textarea';

import { ApiService, apiError } from '../api/api.service';
import { BODY_REQUIRED, MAX_MESSAGE_CHARS, MESSAGE_TYPES, MessageOut, MessageStatus, MessageType } from '../api/models';
import { Severity } from '../shared/status';

/** The work item's mailbox: send info, instruction, pause, resume or cancel; see what became of each message. */
@Component({
  selector: 'sdlc-mailbox-panel',
  imports: [DatePipe, FormsModule, ButtonDirective, Select, Tag, Textarea],
  template: `
    <div class="compose">
      <p-select inputId="message-type" name="type" [options]="types" [ngModel]="type()" (ngModelChange)="type.set($event)" />
      <textarea pTextarea name="body" rows="3" [maxlength]="maxChars" placeholder="Message"
                [ngModel]="body()" (ngModelChange)="body.set($event)"></textarea>
      <button pButton type="button" class="send" [disabled]="!canSend()" (click)="send()">Send</button>
    </div>
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    @for (m of messages(); track m.id) {
      <div class="message">
        <span class="when">{{ m.created_at | date: 'short' }}</span>
        <p-tag [value]="m.type" severity="secondary" />
        <p-tag class="status" [value]="m.status" [severity]="severity(m.status)" />
        <span class="sender">{{ m.sender }}</span>
        @if (m.body) {
          <pre class="text">{{ m.body }}</pre>
        }
        @if (m.note) {
          <span class="note">{{ m.note }}</span>
        }
      </div>
    } @empty {
      <p class="muted">No messages.</p>
    }
  `,
  styles: `
    .compose { display: flex; gap: 0.5rem; align-items: flex-start; margin-bottom: 0.5rem; }
    .compose textarea { flex: 1; }
    .message { display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: baseline; padding: 0.25rem 0;
               border-bottom: 1px solid var(--p-content-border-color); }
    .message pre { flex-basis: 100%; margin: 0; white-space: pre-wrap; word-break: break-word; }
    .when, .sender, .note, .muted { color: var(--p-text-muted-color); }
    .error { color: var(--p-red-600); }
  `,
})
export class MailboxPanel {
  private readonly api = inject(ApiService);
  readonly workItemId = input.required<number>();
  /** Changes on every run event: the list reloads. */
  readonly refresh = input(0);
  readonly types = [...MESSAGE_TYPES];
  readonly maxChars = MAX_MESSAGE_CHARS;
  readonly type = signal<MessageType>('info');
  readonly body = signal('');
  readonly busy = signal(false);
  readonly error = signal('');
  readonly messages = signal<MessageOut[]>([]);
  readonly canSend = computed(
    () => !this.busy() && (!BODY_REQUIRED.includes(this.type()) || this.body().trim().length > 0),
  );

  constructor() {
    effect(() => {
      const id = this.workItemId();
      this.refresh();
      untracked(() => this.load(id));
    });
  }

  load(id = this.workItemId()): void {
    this.api.messages(id).subscribe({ next: (m) => this.messages.set(m), error: (e: unknown) => this.error.set(apiError(e)) });
  }

  send(): void {
    if (!this.canSend()) {
      return;
    }
    this.busy.set(true);
    this.error.set('');
    this.api.postMessage(this.workItemId(), { type: this.type(), body: this.body() }).subscribe({
      next: () => {
        this.body.set('');
        this.busy.set(false);
        this.load();
      },
      error: (e: unknown) => {
        this.error.set(apiError(e));
        this.busy.set(false);
      },
    });
  }

  severity(status: MessageStatus): Severity {
    return status === 'applied' ? 'success' : status === 'rejected' ? 'danger' : status === 'delivered' ? 'info' : 'warn';
  }
}
