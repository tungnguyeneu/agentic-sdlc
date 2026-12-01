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
    <div class="page">
      @if (approval(); as a) {
        <header class="head">
          <span class="muted crumbs"><a routerLink="/approvals">Approvals</a> / {{ a.id }}</span>
          <h1>{{ kindLabels[a.kind] }} <p-tag [value]="a.status" /></h1>
          <div class="meta">
            <a [routerLink]="['/runs', a.run_id]">Run {{ a.run_id }}</a>
            <span>stage {{ a.stage }}</span>
            <span>requested {{ a.requested_at | date: 'short' }}</span>
            <span>expires {{ a.expires_at | date: 'short' }}</span>
            @if (a.checkpoint_sha) {
              <span>checkpoint <code>{{ a.checkpoint_sha.slice(0, 12) }}</code></span>
            }
          </div>
        </header>

        <div class="cols">
          <div class="col-main review">
            @if (a.kind === 'plan' && planText() !== null) {
              <sdlc-plan-review [approval]="a" [planText]="planText()!" [previousText]="previousText()"
                                (comments)="comments.set($event)" (editedPlan)="submitEdit($event)" />
            }
            @if ((a.kind === 'tests' || a.kind === 'pre_pr') && changesText() !== null) {
              <sdlc-changes-review [approval]="a" [changesText]="changesText()!" [prText]="prText()"
                                   (comments)="comments.set($event)" />
            }
            @for (f of flagged(); track f.name) {
              <details class="flagged card">
                <summary>{{ f.name }}</summary>
                <sdlc-artifact-viewer [runId]="a.run_id" [name]="f.name" [version]="f.version" />
              </details>
            }
            @for (name of feedbackArtifacts(); track name.name) {
              <section class="card">
                <h2>{{ name.name }}</h2>
                <sdlc-artifact-viewer [runId]="a.run_id" [name]="name.name" [version]="name.version" />
              </section>
            }
          </div>

          <aside class="decision card" aria-labelledby="decision-h">
            <h2 id="decision-h">Decision</h2>
            <pre class="text summary">{{ a.summary }}</pre>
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
            @if (notice()) {
              <p class="error notice">{{ notice() }}</p>
            }
          </aside>
        </div>
      }
      @if (error()) {
        <p class="error">{{ error() }}</p>
      }
    </div>
  `,
  styles: `
    .head { display: flex; flex-direction: column; gap: 6px; }
    .crumbs { font-size: 13px; }
    h1 { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; font-size: 1.4rem; }
    .review { min-width: 0; }
    .decision { flex: 1 1 360px; max-width: 440px; position: sticky; top: 16px; align-self: flex-start;
                display: flex; flex-direction: column; gap: 10px; box-sizing: border-box; }
    .decision h2 { font-size: 15px; }
    .summary { max-height: 14rem; overflow: auto; color: var(--sdlc-text-2); }
    .outcome { margin: 0; font-weight: 600; }
    .flagged summary { cursor: pointer; }
    @media (max-width: 900px) { .decision { position: static; max-width: none; } }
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
