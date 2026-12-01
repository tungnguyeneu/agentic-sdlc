import { TestBed } from '@angular/core/testing';
import { DiffEditorComponent } from 'ngx-monaco-editor-v2';

import { approval } from '../../testing/approvals';
import { MonacoStubs, monacoStubState } from '../../testing/monaco-stubs';
import { InlineCommentIn } from '../api/models';
import { ChangesReviewComponent } from './changes-review';

const CHANGES = {
  base: 'b',
  head: 'h',
  files: [
    { path: 'src/A.java', status: 'modified', binary: false, truncated: false, flagged: false, original: 'old', modified: 'new' },
    { path: 'logo.png', status: 'added', binary: true, truncated: false, flagged: false, original: null, modified: null },
    { path: 'big.txt', status: 'added', binary: false, truncated: true, flagged: false, original: null, modified: null },
    { path: 'Gone.java', status: 'deleted', binary: false, truncated: false, flagged: false, original: 'x', modified: null },
    { path: 'build.gradle', status: 'modified', binary: false, truncated: false, flagged: true, original: 'a', modified: 'b' },
  ],
};

async function render(kind: 'tests' | 'pre_pr', prText?: string) {
  TestBed.configureTestingModule({ imports: [ChangesReviewComponent] });
  TestBed.overrideComponent(ChangesReviewComponent, {
    remove: { imports: [DiffEditorComponent] },
    add: { imports: MonacoStubs },
  });
  const fixture = TestBed.createComponent(ChangesReviewComponent);
  fixture.componentRef.setInput('approval', approval({ kind }));
  fixture.componentRef.setInput('changesText', JSON.stringify(CHANGES));
  if (prText !== undefined) {
    fixture.componentRef.setInput('prText', prText);
  }
  const comments: InlineCommentIn[][] = [];
  fixture.componentInstance.comments.subscribe((c) => comments.push(c));
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return { fixture, el: fixture.nativeElement as HTMLElement, comments };
}

function select(fixture: { detectChanges(): void }, el: HTMLElement, path: string): void {
  const item = Array.from(el.querySelectorAll('.file')).find((f) => f.textContent?.includes(path)) as HTMLElement;
  item.click();
  fixture.detectChanges();
}

function comment(fixture: { detectChanges(): void }, el: HTMLElement, text: string): void {
  const input = el.querySelector('input.line-comment') as HTMLInputElement;
  input.value = text;
  input.dispatchEvent(new Event('input'));
  fixture.detectChanges();
  const button = Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.trim() === 'Comment on line');
  button!.click();
  fixture.detectChanges();
}

describe('ChangesReviewComponent', () => {
  it('lists flagged build files first with a tag', async () => {
    const { el } = await render('tests');
    const files = Array.from(el.querySelectorAll('.file')).map((f) => f.textContent ?? '');
    expect(files[0]).toContain('build.gradle');
    expect(files[0]).toContain('build file');
  });

  it('shows placeholders for binary and too large files', async () => {
    const { fixture, el } = await render('tests');
    select(fixture, el, 'logo.png');
    expect(el.textContent).toContain('Binary file');
    expect(el.querySelector('ngx-monaco-diff-editor')).toBeNull();
    select(fixture, el, 'big.txt');
    expect(el.textContent).toContain('Too large to show');
  });

  it('comments on the line under the cursor', async () => {
    const { fixture, el, comments } = await render('tests');
    select(fixture, el, 'src/A.java');
    monacoStubState.modifiedLine = 12;
    comment(fixture, el, 'rename this');
    expect(comments.at(-1)).toEqual([{ text: 'rename this', file: 'src/A.java', line: 12 }]);
    select(fixture, el, 'Gone.java');
    monacoStubState.originalLine = 4;
    comment(fixture, el, 'why delete?');
    expect(comments.at(-1)?.[1]).toEqual({ text: 'why delete?', file: 'Gone.java', line: 4 });
    const remove = Array.from(el.querySelectorAll('.comment-list button'))[0] as HTMLButtonElement;
    remove.click();
    fixture.detectChanges();
    expect(comments.at(-1)).toEqual([{ text: 'why delete?', file: 'Gone.java', line: 4 }]);
  });

  it('shows the PR text for a pre-PR approval', async () => {
    const { el } = await render('pre_pr', '# Farewell\n\n<script>x</script>');
    expect(el.querySelector('pre.pr-text')?.textContent).toContain('<script>x</script>');
    expect(el.querySelector('script')).toBeNull();
  });

  it('reports a malformed changes file', async () => {
    TestBed.configureTestingModule({ imports: [ChangesReviewComponent] });
    const fixture = TestBed.createComponent(ChangesReviewComponent);
    fixture.componentRef.setInput('approval', approval({ kind: 'tests' }));
    fixture.componentRef.setInput('changesText', '{"files": 3}');
    fixture.detectChanges();
    expect((fixture.nativeElement as HTMLElement).textContent).toContain('Cannot show the changes');
  });
});

describe('ChangesReviewComponent diff models', () => {
  it('keeps the same model objects across change detection (the editor must not be rebuilt)', async () => {
    const { By } = await import('@angular/platform-browser');
    const { DiffEditorStub } = await import('../../testing/monaco-stubs');
    const { fixture, el } = await render('tests');
    select(fixture, el, 'src/A.java');
    const stub = () => fixture.debugElement.query(By.directive(DiffEditorStub)).componentInstance as InstanceType<typeof DiffEditorStub>;
    const before = [stub().originalModel(), stub().modifiedModel()];
    const input = el.querySelector('input.line-comment') as HTMLInputElement;
    input.value = 'typing';
    input.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    fixture.detectChanges();
    expect(stub().originalModel()).toBe(before[0]);
    expect(stub().modifiedModel()).toBe(before[1]);
    expect(before[1]).toEqual({ code: 'new', language: 'java' });
  });
});

describe('ChangesReviewComponent reselect', () => {
  it('keeps the editor when the selected file is clicked again', async () => {
    const { fixture, el, comments } = await render('tests');
    select(fixture, el, 'build.gradle'); // already selected: flagged files come first
    monacoStubState.modifiedLine = 7;
    comment(fixture, el, 'pin the version');
    expect(comments.at(-1)).toEqual([{ text: 'pin the version', file: 'build.gradle', line: 7 }]);
  });
});
