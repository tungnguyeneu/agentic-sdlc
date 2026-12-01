import { Component, computed, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { DiffEditorComponent, DiffEditorModel, EditorComponent } from 'ngx-monaco-editor-v2';
import { Button } from 'primeng/button';
import { InputText } from 'primeng/inputtext';

import { ApprovalOut, InlineCommentIn } from '../api/models';

interface PlanView {
  title: string;
  summary: string;
  tasks: { id: string; title: string; details: string }[];
  criteria: { id: string; text: string }[];
}

function asPlan(text: string): PlanView | null {
  try {
    const raw = JSON.parse(text) as Record<string, unknown>;
    const list = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? (v as Record<string, unknown>[]) : []);
    return {
      title: String(raw['title'] ?? ''),
      summary: String(raw['summary'] ?? ''),
      tasks: list(raw['tasks']).map((t) => ({
        id: String(t['id'] ?? ''),
        title: String(t['title'] ?? ''),
        details: String(t['details'] ?? ''),
      })),
      criteria: list(raw['acceptance_criteria']).map((c) => ({ id: String(c['id'] ?? ''), text: String(c['text'] ?? '') })),
    };
  } catch {
    return null;
  }
}

/** The plan to approve: its text, comments on acceptance criteria, the changes since the previous version, edit. */
@Component({
  selector: 'sdlc-plan-review',
  imports: [FormsModule, DiffEditorComponent, EditorComponent, Button, InputText],
  template: `
    @if (plan(); as p) {
      <section class="plan">
        <h3>{{ p.title }}</h3>
        @if (p.summary) {
          <pre class="text">{{ p.summary }}</pre>
        }
        <h4>Tasks</h4>
        <ol>
          @for (t of p.tasks; track t.id) {
            <li><strong>{{ t.id }}</strong> {{ t.title }}@if (t.details) { — <span class="muted">{{ t.details }}</span>}</li>
          }
        </ol>
        <h4>Acceptance criteria</h4>
        <ul class="criteria">
          @for (c of p.criteria; track c.id) {
            <li [attr.data-ac]="c.id">
              <strong>{{ c.id }}</strong> {{ c.text }}
              <span class="add">
                <input pInputText [attr.data-criterion]="c.id" placeholder="Comment on {{ c.id }}"
                       [ngModel]="drafts()[c.id] ?? ''" (ngModelChange)="setDraft(c.id, $event)" />
                <p-button label="Comment" size="small" [text]="true" (onClick)="addComment(c.id)" />
              </span>
            </li>
          }
        </ul>
      </section>
    } @else {
      <pre class="text">{{ planText() }}</pre>
    }

    @if (list().length) {
      <ul class="comment-list">
        @for (c of list(); track $index) {
          <li><strong>{{ c.criterion }}</strong>: {{ c.text }}
            <p-button label="Remove" size="small" [text]="true" severity="secondary" (onClick)="remove($index)" />
          </li>
        }
      </ul>
    }

    @if (previousText() !== undefined) {
      <h4>Changes since the previous version</h4>
      <div class="diff">
        <ngx-monaco-diff-editor [options]="diffOptions" [originalModel]="previousModel()" [modifiedModel]="currentModel()" />
      </div>
    }

    <div class="edit">
      @if (!editing()) {
        <p-button label="Edit plan" [outlined]="true" (onClick)="startEdit()" />
      } @else {
        <div class="editor"><ngx-monaco-editor [options]="jsonOptions" [(ngModel)]="editText" /></div>
        @if (editError()) {
          <p class="error">{{ editError() }}</p>
        }
        <div class="row">
          <p-button label="Save as edit" (onClick)="saveEdit()" />
          <p-button label="Cancel edit" severity="secondary" [text]="true" (onClick)="editing.set(false)" />
        </div>
      }
    </div>
  `,
  styles: `
    .muted { color: var(--p-text-muted-color); }
    .criteria li { margin-bottom: 0.5rem; }
    .add { display: inline-flex; gap: 0.25rem; margin-left: 0.5rem; }
    .diff, .editor { height: 22rem; border: 1px solid var(--p-content-border-color); }
    .diff > *, .editor > * { height: 100%; }
    .edit { margin: 1rem 0; }
    .row { display: flex; gap: 0.5rem; margin-top: 0.5rem; }
    .error { color: var(--p-red-600); }
  `,
})
export class PlanReviewComponent {
  readonly approval = input.required<ApprovalOut>();
  readonly planText = input.required<string>();
  readonly previousText = input<string | undefined>(undefined);
  readonly comments = output<InlineCommentIn[]>();
  readonly editedPlan = output<Record<string, unknown>>();
  readonly plan = computed(() => asPlan(this.planText()));
  readonly list = signal<InlineCommentIn[]>([]);
  readonly drafts = signal<Record<string, string>>({});
  readonly editing = signal(false);
  readonly editError = signal('');
  readonly currentModel = computed<DiffEditorModel>(() => ({ code: this.planText(), language: 'json' }));
  readonly previousModel = computed<DiffEditorModel>(() => ({ code: this.previousText() ?? '', language: 'json' }));
  readonly diffOptions = { readOnly: true, automaticLayout: true, renderSideBySide: true };
  readonly jsonOptions = { language: 'json', automaticLayout: true, minimap: { enabled: false } };
  editText = '';

  setDraft(criterion: string, text: string): void {
    this.drafts.update((d) => ({ ...d, [criterion]: text }));
  }

  addComment(criterion: string): void {
    const text = (this.drafts()[criterion] ?? '').trim();
    if (!text) {
      return;
    }
    this.list.update((l) => [...l, { text, criterion }]);
    this.setDraft(criterion, '');
    this.comments.emit(this.list());
  }

  remove(index: number): void {
    this.list.update((l) => l.filter((_, i) => i !== index));
    this.comments.emit(this.list());
  }

  startEdit(): void {
    const parsed = this.plan() ? JSON.parse(this.planText()) : null;
    this.editText = parsed ? JSON.stringify(parsed, null, 2) : this.planText();
    this.editError.set('');
    this.editing.set(true);
  }

  saveEdit(): void {
    let parsed: unknown;
    try {
      parsed = JSON.parse(this.editText);
    } catch (e) {
      this.editError.set(`Invalid JSON: ${e instanceof Error ? e.message : String(e)}`);
      return;
    }
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      this.editError.set('Invalid JSON: the plan must be an object');
      return;
    }
    this.editError.set('');
    this.editedPlan.emit(parsed as Record<string, unknown>);
  }
}
