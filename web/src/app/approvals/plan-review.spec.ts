import { TestBed } from '@angular/core/testing';
import { DiffEditorComponent, EditorComponent } from 'ngx-monaco-editor-v2';

import { approval } from '../../testing/approvals';
import { MonacoStubs } from '../../testing/monaco-stubs';
import { InlineCommentIn } from '../api/models';
import { PlanReviewComponent } from './plan-review';

const PLAN = {
  title: 'Farewell <b>bold</b>',
  summary: 'Add a farewell.',
  tasks: [{ id: 'T-1', title: 'Service', details: 'GreetingService.farewell' }],
  acceptance_criteria: [
    { id: 'AC-1', text: 'returns Goodbye' },
    { id: 'AC-2', text: 'blank name is 400' },
  ],
};

async function render(previous?: string) {
  TestBed.configureTestingModule({ imports: [PlanReviewComponent] });
  TestBed.overrideComponent(PlanReviewComponent, {
    remove: { imports: [EditorComponent, DiffEditorComponent] },
    add: { imports: MonacoStubs },
  });
  const fixture = TestBed.createComponent(PlanReviewComponent);
  fixture.componentRef.setInput('approval', approval({ kind: 'plan', stage: 'plan' }));
  fixture.componentRef.setInput('planText', JSON.stringify(PLAN));
  if (previous !== undefined) {
    fixture.componentRef.setInput('previousText', previous);
  }
  const comments: InlineCommentIn[][] = [];
  const edited: unknown[] = [];
  fixture.componentInstance.comments.subscribe((c) => comments.push(c));
  fixture.componentInstance.editedPlan.subscribe((p) => edited.push(p));
  fixture.detectChanges();
  await fixture.whenStable();
  return { fixture, el: fixture.nativeElement as HTMLElement, comments, edited };
}

function click(el: HTMLElement, label: string): void {
  const button = Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.trim() === label);
  if (!button) {
    throw new Error(`no button ${label}`);
  }
  button.click();
}

describe('PlanReviewComponent', () => {
  it('renders the plan as text', async () => {
    const { el } = await render();
    expect(el.textContent).toContain('Farewell <b>bold</b>');
    expect(el.querySelector('b')).toBeNull();
    expect(el.textContent).toContain('T-1');
    expect(el.textContent).toContain('AC-2');
    expect(el.textContent).toContain('blank name is 400');
  });

  it('comments on an acceptance criterion', async () => {
    const { fixture, el, comments } = await render();
    const input = el.querySelector('input[data-criterion="AC-2"]') as HTMLInputElement;
    input.value = 'also a null name';
    input.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    click(el.querySelector('[data-ac="AC-2"]') as HTMLElement, 'Comment');
    fixture.detectChanges();
    expect(comments.at(-1)).toEqual([{ text: 'also a null name', criterion: 'AC-2' }]);
    expect(el.textContent).toContain('also a null name');
    click(el.querySelector('.comment-list') as HTMLElement, 'Remove');
    fixture.detectChanges();
    expect(comments.at(-1)).toEqual([]);
  });

  it('plan edit with bad JSON sends nothing', async () => {
    const { fixture, el, edited } = await render();
    click(el, 'Edit plan');
    fixture.detectChanges();
    await fixture.whenStable();
    const editor = el.querySelector('textarea.editor-stub') as HTMLTextAreaElement;
    editor.value = '{ broken';
    editor.dispatchEvent(new Event('input'));
    click(el, 'Save as edit');
    fixture.detectChanges();
    expect(edited).toEqual([]);
    expect(el.textContent).toContain('Invalid JSON');
    editor.value = JSON.stringify({ ...PLAN, title: 'Edited' });
    editor.dispatchEvent(new Event('input'));
    click(el, 'Save as edit');
    expect(edited).toEqual([{ ...PLAN, title: 'Edited' }]);
  });

  it('shows the version diff only with a previous version', async () => {
    expect((await render()).el.querySelector('ngx-monaco-diff-editor')).toBeNull();
    TestBed.resetTestingModule();
    const { el } = await render('{"title": "v1"}');
    expect(el.querySelector('ngx-monaco-diff-editor')).not.toBeNull();
    expect(el.querySelector('.diff-stub-original')?.textContent).toContain('v1');
  });
});
