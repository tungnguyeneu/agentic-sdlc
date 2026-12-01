import { Component, OnInit, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { EditorComponent } from 'ngx-monaco-editor-v2';
import { Button } from 'primeng/button';
import { Checkbox } from 'primeng/checkbox';
import { InputNumber } from 'primeng/inputnumber';
import { InputText } from 'primeng/inputtext';
import { Select } from 'primeng/select';

import { ApiService, apiError } from '../api/api.service';
import { Autonomy, RepositoryOut } from '../api/models';
import { ConfigForm, RETRY_CAP_KEYS, toConfig, toForm } from './config-form';

@Component({
  selector: 'sdlc-repository-settings',
  imports: [FormsModule, RouterLink, EditorComponent, Button, Checkbox, InputNumber, InputText, Select],
  template: `
    <div class="page">
    <a routerLink="/repositories">← Repositories</a>
    @if (repo(); as r) {
      <h1>{{ r.name }}</h1>
      <p class="muted">{{ r.url }}</p>
      <form class="grid" (ngSubmit)="save()">
        <label for="autonomy">Autonomy</label>
        <p-select inputId="autonomy" name="autonomy" [options]="autonomies" [(ngModel)]="autonomy" />
        <label for="tool">Build tool</label>
        <p-select inputId="tool" name="tool" [options]="tools" optionLabel="label" optionValue="value"
                  [(ngModel)]="buildTool" />
        <label for="threshold">Coverage threshold (0–1)</label>
        <p-inputnumber inputId="threshold" name="threshold" [(ngModel)]="form.coverageThreshold"
                       [min]="0" [max]="1" [minFractionDigits]="2" [maxFractionDigits]="2" />
        <label for="branches">Branch coverage</label>
        <p-checkbox inputId="branches" name="branches" [binary]="true" [(ngModel)]="form.coverageBranches" />
        @for (key of capKeys; track key) {
          <label [for]="'cap-' + key">Retry cap: {{ key }}</label>
          <p-inputnumber [inputId]="'cap-' + key" [name]="'cap-' + key" [(ngModel)]="form.retryCaps[key]" [min]="0" />
        }
        <label for="tokens">Token budget</label>
        <p-inputnumber inputId="tokens" name="tokens" [(ngModel)]="form.maxTokens" [min]="1" />
        <label for="sonar">Sonar project key</label>
        <input pInputText id="sonar" name="sonar" [(ngModel)]="form.sonarKey" />
        <label for="triage">Failure triage</label>
        <p-checkbox inputId="triage" name="triage" [binary]="true" [(ngModel)]="form.triage" />
        <label for="approveTests">Always approve tests</label>
        <p-checkbox inputId="approveTests" name="approveTests" [binary]="true" [(ngModel)]="form.approveTests" />
        <label for="approvePlan">Approve the plan</label>
        <p-checkbox inputId="approvePlan" name="approvePlan" [binary]="true" [(ngModel)]="form.approvePlan" />
        <span class="wide">
          <h3>Advanced (JSON)</h3>
          <p class="muted">Every key of the config; the fields above are written into it on save.</p>
          <div class="editor">
            <ngx-monaco-editor name="advanced" [options]="jsonOptions" [(ngModel)]="advanced" />
          </div>
        </span>
        @if (error()) {
          <p class="error wide">{{ error() }}</p>
        }
        @if (saved()) {
          <p class="ok wide">Saved.</p>
        }
        <p-button class="wide" type="submit" label="Save" [disabled]="busy()" />
      </form>
    }
    </div>
  `,
  styles: `
    .grid { display: grid; grid-template-columns: 14rem 1fr; gap: 0.5rem 1rem; align-items: center; max-width: 50rem; }
    .wide { grid-column: 1 / -1; }
    .editor { height: 18rem; border: 1px solid var(--p-content-border-color); }
    .editor ngx-monaco-editor { height: 100%; }
    .muted { color: var(--p-text-muted-color); }
    .error { color: var(--p-red-600); }
    .ok { color: var(--p-green-600); }
  `,
})
export class RepositorySettings implements OnInit {
  private readonly api = inject(ApiService);
  readonly id = input.required<string>();
  readonly repo = signal<RepositoryOut | null>(null);
  readonly error = signal('');
  readonly saved = signal(false);
  readonly busy = signal(false);
  readonly capKeys = RETRY_CAP_KEYS;
  readonly autonomies: Autonomy[] = ['supervised', 'standard', 'autonomous'];
  readonly tools = [
    { label: 'detect', value: null },
    { label: 'gradle', value: 'gradle' },
    { label: 'maven', value: 'maven' },
  ];
  readonly jsonOptions = { language: 'json', automaticLayout: true, minimap: { enabled: false } };
  form: ConfigForm = toForm({});
  autonomy: Autonomy = 'supervised';
  buildTool: 'gradle' | 'maven' | null = null;
  advanced = '{}';

  ngOnInit(): void {
    this.api.repository(Number(this.id())).subscribe({
      next: (r) => this.load(r),
      error: (e: unknown) => this.error.set(apiError(e)),
    });
  }

  save(): void {
    this.saved.set(false);
    let base: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(this.advanced);
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('the config must be a JSON object');
      }
      base = parsed as Record<string, unknown>;
    } catch (e) {
      this.error.set(`Invalid JSON: ${e instanceof Error ? e.message : String(e)}`);
      return;
    }
    this.busy.set(true);
    const body = { autonomy_level: this.autonomy, build_tool: this.buildTool, config: toConfig(this.form, base) };
    this.api.updateRepository(Number(this.id()), body).subscribe({
      next: (r) => {
        this.load(r);
        this.saved.set(true);
        this.busy.set(false);
      },
      error: (e: unknown) => {
        this.error.set(apiError(e));
        this.busy.set(false);
      },
    });
  }

  private load(r: RepositoryOut): void {
    this.repo.set(r);
    this.form = toForm(r.config);
    this.autonomy = r.autonomy_level;
    this.buildTool = r.build_tool;
    this.advanced = JSON.stringify(r.config, null, 2);
    this.error.set('');
  }
}
