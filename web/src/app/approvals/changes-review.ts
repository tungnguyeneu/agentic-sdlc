import { Component, computed, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { DiffEditorComponent, DiffEditorModel } from 'ngx-monaco-editor-v2';
import { Button } from 'primeng/button';
import { InputText } from 'primeng/inputtext';
import { Tag } from 'primeng/tag';

import { ApprovalOut, InlineCommentIn } from '../api/models';
import { ChangeSet, ChangedFile, languageFor, orderFiles, parseChanges } from './changes';

interface Position {
  lineNumber: number;
}
interface SideEditor {
  getPosition(): Position | null;
}
interface DiffEditorLike {
  getModifiedEditor(): SideEditor;
  getOriginalEditor(): SideEditor;
}

const ICONS: Record<ChangedFile['status'], string> = { added: '+', modified: '~', deleted: '−' };

/** The tests or pre-PR change set: file list, one Monaco diff at a time, comments on a line. */
@Component({
  selector: 'sdlc-changes-review',
  imports: [FormsModule, DiffEditorComponent, Button, InputText, Tag],
  template: `
    @if (parsed(); as set) {
      <div class="review">
        <ul class="files">
          @for (f of files(); track f.path) {
            <li class="file" [class.selected]="f.path === selected()?.path" (click)="choose(f)">
              <span class="status">{{ icons[f.status] }}</span>
              <span class="path">{{ f.path }}</span>
              @if (f.flagged) {
                <p-tag value="build file" severity="warn" />
              }
            </li>
          }
        </ul>
        <div class="view">
          @if (selected(); as f) {
            <h4>{{ f.path }} <span class="muted">({{ f.status }})</span></h4>
            @if (f.binary) {
              <p class="placeholder">Binary file</p>
            } @else if (f.truncated) {
              <p class="placeholder">Too large to show (see diff.patch)</p>
            } @else {
              @for (one of [f]; track one.path) {
                <div class="diff">
                  <ngx-monaco-diff-editor [options]="options" [originalModel]="originalModel()"
                                          [modifiedModel]="modifiedModel()" (onInit)="editor = $any($event)" />
                </div>
              }
            }
            <div class="row">
              <input pInputText class="line-comment" placeholder="Comment on the line under the cursor"
                     [(ngModel)]="draft" />
              <p-button label="Comment on line" size="small" (onClick)="addComment(f)" />
            </div>
          }
        </div>
      </div>
    } @else {
      <p class="error">Cannot show the changes: {{ parseError() }}</p>
    }

    @if (list().length) {
      <ul class="comment-list">
        @for (c of list(); track $index) {
          <li>
            <code>{{ c.file }}{{ c.line ? ':' + c.line : '' }}</code> {{ c.text }}
            <p-button label="Remove" size="small" [text]="true" severity="secondary" (onClick)="remove($index)" />
          </li>
        }
      </ul>
    }

    @if (approval().kind === 'pre_pr' && prText() !== undefined) {
      <h4>PR text</h4>
      <pre class="text pr-text">{{ prText() }}</pre>
    }
  `,
  styles: `
    .review { display: flex; gap: 1rem; }
    .files { list-style: none; padding: 0; margin: 0; width: 20rem; flex: none; max-height: 32rem; overflow: auto; }
    .file { display: flex; gap: 0.5rem; align-items: center; padding: 0.25rem; cursor: pointer; }
    .file.selected { background: var(--p-highlight-background); }
    .path { word-break: break-all; }
    .view { flex: 1; min-width: 0; }
    .diff { height: 28rem; border: 1px solid var(--p-content-border-color); }
    .diff > * { height: 100%; }
    .row { display: flex; gap: 0.5rem; margin-top: 0.5rem; }
    .row input { flex: 1; }
    .placeholder, .muted { color: var(--p-text-muted-color); }
    .pr-text { border: 1px solid var(--p-content-border-color); padding: 0.75rem; }
    .error { color: var(--p-red-600); }
  `,
})
export class ChangesReviewComponent {
  readonly approval = input.required<ApprovalOut>();
  readonly changesText = input.required<string>();
  readonly prText = input<string | undefined>(undefined);
  readonly comments = output<InlineCommentIn[]>();
  readonly icons = ICONS;
  readonly options = { readOnly: true, automaticLayout: true, renderSideBySide: true, originalEditable: false };
  private readonly result = computed<{ set: ChangeSet | null; error: string }>(() => {
    try {
      return { set: parseChanges(JSON.parse(this.changesText())), error: '' };
    } catch (e) {
      return { set: null, error: e instanceof Error ? e.message : String(e) };
    }
  });
  readonly parsed = computed(() => this.result().set);
  readonly parseError = computed(() => this.result().error);
  readonly files = computed(() => orderFiles(this.parsed()?.files ?? []));
  readonly chosen = signal<ChangedFile | null>(null);
  readonly selected = computed(() => this.chosen() ?? this.files()[0] ?? null);
  // One object per selected file: the wrapper rebuilds the whole editor (cursor, scroll, diff) on a new input.
  readonly originalModel = computed<DiffEditorModel>(() => this.model('original'));
  readonly modifiedModel = computed<DiffEditorModel>(() => this.model('modified'));
  readonly list = signal<InlineCommentIn[]>([]);
  editor: DiffEditorLike | null = null;
  draft = '';

  choose(f: ChangedFile): void {
    if (f.path !== this.selected()?.path) {
      this.editor = null; // a new diff editor comes with the new file (its onInit sets it)
    }
    this.chosen.set(f);
  }


  private model(side: 'original' | 'modified'): DiffEditorModel {
    const f = this.selected();
    return { code: f?.[side] ?? '', language: f ? languageFor(f.path) : 'plaintext' };
  }

  addComment(f: ChangedFile): void {
    const text = this.draft.trim();
    if (!text) {
      return;
    }
    const side = f.status === 'deleted' ? this.editor?.getOriginalEditor() : this.editor?.getModifiedEditor();
    const line = side?.getPosition()?.lineNumber ?? null;
    this.list.update((l) => [...l, line ? { text, file: f.path, line } : { text, file: f.path }]);
    this.draft = '';
    this.comments.emit(this.list());
  }

  remove(index: number): void {
    this.list.update((l) => l.filter((_, i) => i !== index));
    this.comments.emit(this.list());
  }
}
