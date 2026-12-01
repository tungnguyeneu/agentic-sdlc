import { DatePipe } from '@angular/common';
import { Component, OnInit, computed, inject, input, signal, viewChild } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { Tag } from 'primeng/tag';

import { ApiService, apiError } from '../api/api.service';
import { ApprovalOut, ArtifactOut, InlineCommentIn } from '../api/models';
import { ArtifactViewer } from '../shared/artifact-viewer';
import { DecisionFormComponent, STALE_MESSAGE } from './decision-form';
import { ChangesReviewComponent } from './changes-review';
import { PlanReviewComponent } from './plan-review';

export const KIND_LABELS: Record<ApprovalOut['kind'], string> = {
  plan: 'Plan approval',
  tests: 'Tests approval',
  pre_pr: 'Pre-PR approval',
  question: 'Question from an agent',
  escalation: 'Escalation',
  manual_fix: 'Fix by hand',
};

@Component({
  selector: 'sdlc-approval-page',
  imports: [DatePipe, RouterLink, Tag, ArtifactViewer, DecisionFormComponent, PlanReviewComponent, ChangesReviewComponent],
  template: `
    @if (approval(); as a) {
      <header>
        <h2>{{ kindLabels[a.kind] }} <p-tag [value]="a.status" /></h2>
        <div class="meta">
          <a [routerLink]="['/runs', a.run_id]">Run {{ a.run_id }}</a>
          <span>stage {{ a.stage }}</span>
          <span>requested {{ a.requested_at | date: 'short' }}</span>
          <span>expires {{ a.expires_at | date: 'short' }}</span>
          @if (a.checkpoint_sha) {
            <span>checkpoint <code>{{ a.checkpoint_sha.slice(0, 12) }}</code></span>
          }
        </div>
        <pre class="text summary">{{ a.summary }}</pre>
      </header>

      @if (a.kind === 'plan' && planText() !== null) {
        <sdlc-plan-review [approval]="a" [planText]="planText()!" [previousText]="previousText()"
                          (comments)="comments.set($event)" (editedPlan)="submitEdit($event)" />
      }

      @if ((a.kind === 'tests' || a.kind === 'pre_pr') && changesText() !== null) {
        <sdlc-changes-review [approval]="a" [changesText]="changesText()!" [prText]="prText()"
                             (comments)="comments.set($event)" />
      }
      @for (f of flagged(); track f.name) {
        <details class="flagged">
          <summary>{{ f.name }}</summary>
          <sdlc-artifact-viewer [runId]="a.run_id" [name]="f.name" [version]="f.version" />
        </details>
      }

      @for (name of feedbackArtifacts(); track name.name) {
        <h3>{{ name.name }}</h3>
        <sdlc-artifact-viewer [runId]="a.run_id" [name]="name.name" [version]="name.version" />
      }

      @if (a.status === 'pending') {
        <sdlc-decision-form [approval]="a" [comments]="comments()" (decided)="onDecided($event)" (stale)="onStale()" />
      } @else {
        <p class="outcome">
          {{ a.decision ?? a.status }}@if (a.decided_by) { by {{ a.decided_by }}}
          @if (a.reentry_stage) { (re-entry {{ a.reentry_stage }})}
        </p>
        @if (a.comment) {
          <pre class="text">{{ a.comment }}</pre>
        }
      }
    }
    @if (notice()) {
      <p class="error notice">{{ notice() }}</p>
    }
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
  `,
  styles: `
    h2 { display: flex; gap: 0.75rem; align-items: center; }
    .meta { display: flex; gap: 1.5rem; flex-wrap: wrap; color: var(--p-text-muted-color); }
    .summary { margin: 1rem 0; }
    .error { color: var(--p-red-600); }
  `,
})
export class ApprovalPage implements OnInit {
  private readonly api = inject(ApiService);
  private readonly router = inject(Router);
  readonly id = input.required<string>();
  readonly approval = signal<ApprovalOut | null>(null);
  readonly comments = signal<InlineCommentIn[]>([]);
  readonly error = signal('');
  readonly notice = signal('');
  readonly planText = signal<string | null>(null);
  readonly previousText = signal<string | undefined>(undefined);
  readonly changesText = signal<string | null>(null);
  readonly prText = signal<string | undefined>(undefined);
  readonly flagged = signal<ArtifactOut[]>([]);
  readonly kindLabels = KIND_LABELS;
  readonly form = viewChild(DecisionFormComponent);
  readonly feedbackArtifacts = computed(() =>
    (this.approval()?.artifacts ?? []).filter((a) => a.name.startsWith('feedback-')),
  );

  ngOnInit(): void {
    this.load();
  }

  load(): void {
    this.api.approval(Number(this.id())).subscribe({
      next: (a) => {
        this.approval.set(a);
        this.loadPlan(a);
        this.loadChanges(a);
      },
      error: (e: unknown) => this.error.set(apiError(e)),
    });
  }

  onStale(): void {
    // The form goes away when the reloaded request is no longer pending: the page keeps the message.
    this.notice.set(STALE_MESSAGE);
    this.load();
  }

  submitEdit(plan: Record<string, unknown>): void {
    const form = this.form();
    if (form) {
      form.planToSend.set(plan);
      form.submit('edit');
    }
  }

  private loadChanges(a: ApprovalOut): void {
    if (a.kind !== 'tests' && a.kind !== 'pre_pr') {
      return;
    }
    for (const ref of a.artifacts) {
      if (ref.name === 'changes.json' || ref.name === 'pr.md') {
        this.api.artifactText(a.run_id, ref.name, ref.version).subscribe({
          next: (t) => (ref.name === 'pr.md' ? this.prText.set(t) : this.changesText.set(t)),
          error: (e: unknown) => this.error.set(apiError(e)),
        });
      }
    }
    if (a.kind === 'pre_pr') {
      this.api.artifacts(a.run_id).subscribe({
        next: (all) => {
          const latest = new Map<string, ArtifactOut>();
          for (const x of all) {
            if (x.name.startsWith('build-files-') || x.name.startsWith('sonar-hotspots-')) {
              latest.set(x.name, x);
            }
          }
          this.flagged.set([...latest.values()]);
        },
        error: () => undefined,
      });
    }
  }

  private loadPlan(a: ApprovalOut): void {
    const ref = a.kind === 'plan' ? a.artifacts.find((x) => x.name === 'plan.json') : undefined;
    if (!ref) {
      return;
    }
    this.api.artifactText(a.run_id, ref.name, ref.version).subscribe({
      next: (t) => this.planText.set(t),
      error: (e: unknown) => this.error.set(apiError(e)),
    });
    if (ref.version > 1) {
      this.api.artifactText(a.run_id, ref.name, ref.version - 1).subscribe({
        next: (t) => this.previousText.set(t),
        error: () => undefined,
      });
    }
  }

  onDecided(result: ApprovalOut): void {
    this.approval.set(result);
    void this.router.navigate(['/runs', result.run_id]);
  }
}
