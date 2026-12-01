import { Component, effect, inject, input, signal } from '@angular/core';

import { ApiService, apiError } from '../api/api.service';

/** An artifact's text, always shown as plain text (never rendered as HTML or Markdown). */
@Component({
  selector: 'sdlc-artifact-viewer',
  template: `
    @if (error()) {
      <p class="error">{{ error() }}</p>
    } @else {
      <pre class="text artifact">{{ text() }}</pre>
    }
  `,
  styles: `.artifact { max-height: 70vh; overflow: auto; font-size: 0.85rem; }`,
})
export class ArtifactViewer {
  private readonly api = inject(ApiService);
  readonly runId = input.required<number>();
  readonly name = input.required<string>();
  readonly version = input<number | undefined>(undefined);
  readonly text = signal('');
  readonly error = signal('');

  constructor() {
    effect(() => {
      this.api.artifactText(this.runId(), this.name(), this.version()).subscribe({
        next: (t) => {
          this.text.set(t);
          this.error.set('');
        },
        error: (e: unknown) => this.error.set(apiError(e)),
      });
    });
  }
}
