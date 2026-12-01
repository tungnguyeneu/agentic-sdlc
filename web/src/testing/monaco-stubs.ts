// Stand-ins for ngx-monaco-editor-v2's components in unit tests: Monaco only runs in a real browser.
import { AfterViewInit, Component, forwardRef, input, output } from '@angular/core';
import { ControlValueAccessor, NG_VALUE_ACCESSOR } from '@angular/forms';

interface StubModel {
  code: string;
  language: string;
}

/** The cursor lines the fake diff editor reports; tests set them. */
export const monacoStubState = { modifiedLine: 1, originalLine: 1 };

const fakeDiffEditor = {
  getModifiedEditor: () => ({ getPosition: () => ({ lineNumber: monacoStubState.modifiedLine, column: 1 }) }),
  getOriginalEditor: () => ({ getPosition: () => ({ lineNumber: monacoStubState.originalLine, column: 1 }) }),
};

@Component({
  selector: 'ngx-monaco-diff-editor',
  template: `<pre class="diff-stub-original">{{ originalModel()?.code }}</pre>
    <pre class="diff-stub-modified">{{ modifiedModel()?.code }}</pre>`,
})
export class DiffEditorStub implements AfterViewInit {
  readonly options = input<unknown>();
  readonly originalModel = input<StubModel>();
  readonly modifiedModel = input<StubModel>();
  readonly insideNg = input<boolean>(false);
  readonly onInit = output<unknown>();

  ngAfterViewInit(): void {
    this.onInit.emit(fakeDiffEditor);
  }
}

@Component({
  selector: 'ngx-monaco-editor',
  template: `<textarea class="editor-stub" [value]="value" (input)="onInput($event)"></textarea>`,
  providers: [{ provide: NG_VALUE_ACCESSOR, useExisting: forwardRef(() => EditorStub), multi: true }],
})
export class EditorStub implements ControlValueAccessor {
  readonly options = input<unknown>();
  readonly insideNg = input<boolean>(false);
  readonly onInit = output<unknown>();
  value = '';
  private onChange: (value: string) => void = () => undefined;

  writeValue(value: unknown): void {
    this.value = typeof value === 'string' ? value : '';
  }

  registerOnChange(fn: (value: string) => void): void {
    this.onChange = fn;
  }

  registerOnTouched(): void {
    // not needed in tests
  }

  onInput(event: Event): void {
    this.value = (event.target as HTMLTextAreaElement).value;
    this.onChange(this.value);
  }
}

export const MonacoStubs = [DiffEditorStub, EditorStub];
