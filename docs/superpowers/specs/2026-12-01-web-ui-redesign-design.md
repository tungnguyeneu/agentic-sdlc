# Web UI redesign: better UX and flows — design

Status: approved by the user on 2026-12-01 ("ok, write the spec and implement"), from the mockups on the design
canvas https://claude.ai/artifact/1SxTrQa1ZLGVCaMq2ZFWsF (five screens: Overview, Run, Approval, New run, Work item).

## Goal

Rework the Angular UI (`web/`) so the four daily tasks take fewer clicks and less hunting: seeing what needs you and
what runs, watching a run live, answering approvals, and starting runs and follow-ups. Same features as today: no
new backend endpoints, no new npm packages, no new external services.

## Constraints

- Angular 22, standalone components, signals; PrimeNG with the Aura theme (a `definePreset` from
  `@primeuix/themes`, already installed). Monaco for diffs as today.
- No web fonts: the mockups use Inter and JetBrains Mono, the app uses the system stacks (`system-ui, sans-serif`
  and `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`). Loading Google Fonts would be a new external
  service, bundling them a new dependency.
- Untrusted text (requests, summaries, logs, comments, artifacts) only through text interpolation, never
  `innerHTML` (CLAUDE.md). Existing hostile-text tests stay.
- Accessible as built: real links and buttons, labels on inputs, `aria-current` on the active menu entry,
  `aria-label` on icon-only buttons, text contrast at least 4.5:1, touch targets at least 40 px.
- Works at phone width: the top bar wraps, side columns stack under the main column, wide tables scroll in a box.
- The public API stays as it is. The UI reads `GET /api/runs` (latest 50), `GET /api/approvals?status=pending`,
  `GET /api/repositories` and the run, approval, work-item, log and event endpoints it uses today.

## Visual language

- Page ground `#F6F7F9`, cards white with a `#E3E6EB` border and 12 px radius, text `#14171F`, muted text
  `#5B6270`, primary blue `#2F5BEA` (Aura `primary` palette built around it).
- Status colours (background / text): running `#E6EEFF` / `#1E40AF`; waiting for a human `#FEF3C7` / `#92400E`;
  done `#DCFCE7` / `#166534`; failed `#FEE2E2` / `#991B1B`; queued, cancelled, interrupted, parked `#EEF0F3` /
  `#3D4452`. Pipeline segments: passed `#15803D`, running `#2F5BEA`, waiting `#D97706`, failed `#B91C1C`, not yet
  run `#D7DBE2`. Every state also has a text label, never colour alone.
- Defined once as CSS custom properties in `web/src/styles.scss` (`--sdlc-*`) and used by every component.

## Shell

- A top bar replaces the left menu: brand, then `Overview`, `Runs`, `Approvals` (with the pending count badge,
  `p-badge`, polled every 5 s as today), `Repositories`, and a primary `New run` link on the right.
- `/` opens the Overview (it redirected to `/runs`). `/runs` stays the full run list.
- There is no work-item list (no endpoint); a work item is reached from its runs, as today.

## Overview (`/`)

One page, refreshed every 5 s, four sections, each with an empty state:

1. **Needs you**: one card per pending approval, newest first. Card: the kind label (`Plan approval`,
   `Tests approval`, `Pre-PR approval`, `Question`, `Escalation`, `Fix by hand`), `run #N · repository · launcher`
   (from the loaded runs; only `run #N` when the run is not among them), "waiting 4 min" from `requested_at`, the
   run title, the approval summary cut at 240 characters, a primary link to `/approvals/:id` labelled by kind
   (`Review plan`, `Review tests`, `Review changes`, `Answer`, `Resolve`, `Resolve`) and an `Open run` link.
2. **Active runs**: runs whose status is not ended (`ENDED` in `models.ts`), newest first. Row: `#id`, title and
   status label, repository, launcher, the pipeline strip (nine segments) with "stage · what it waits for", elapsed
   time since `started_at` (or `created_at`). The row links to the run.
3. **Recently finished**: the eight newest ended runs. Row: status tag, `#id`, title, "repository · launcher ·
   duration" or, for `FAILED`, the first line of `error`; a `PR` link when `pr_url` is set.
4. **Repositories**: name, autonomy level, "N recent runs" (among the loaded runs), links `Start run`
   (`/runs/new?repo=<id>`) and `Settings`.

## Run page (`/runs/:id`)

- Breadcrumb `Runs / Work item #N / Run #M`.
- Header: `h1` with the run title and the status tag, then a meta line (`#id`, repository, branch, launcher, job
  kind, started time and elapsed), then actions: `Pull request` (when `pr_url`), `Cancel run` (when cancellable,
  with the confirmation as today).
- An amber banner when `pending_approval_id` is set: "A human decision is waiting for you" with the
  `Open pending approval` link. A red box with the error when the run failed.
- **Pipeline stepper**: nine tiles in pipeline order. Each tile: state mark, stage name, the latest attempt's
  summary (first line, 80 characters), duration, and "attempt N" when more than one. Below it, a collapsed
  `All attempts` section keeps today's table (every attempt, tokens and cost).
- Two columns:
  - **Live log** (main): dark panel, the same streaming and 5000-line cap as today. Filter chips: `All`, one per
    stage that has lines, `Warnings` (level warning or error). A `Follow` checkbox: on, the box scrolls to new
    lines; scrolling up turns it off, scrolling back to the bottom turns it on.
  - **Side**: the request text (`pre.request`), artifacts (a link list that opens the viewer dialog), the mailbox
    panel, and the follow-up form when the run ended `DONE` or `FAILED`.

## Approval page (`/approvals/:id`)

- Header: `h1` with the kind label and status tag; meta line with links to the run and the work item's branch,
  stage, requested and expiry times, checkpoint.
- Two columns: the review (plan review, or the changes review with its file list and Monaco diff, flagged files and
  feedback artifacts, unchanged) on the left; on the right a sticky **Decision** panel holding the approval summary
  and the decision form (question and choices, re-entry stage, comment, buttons) or, once decided, the outcome.
  The panel stays in view while the diff scrolls; at phone width it follows the review. (The mockup's one-line
  bottom bar cannot hold the re-entry choices and the answer box.)
- After a decision the page goes to the run, as today.

## New run (`/runs/new`)

- Repository as radio cards (name, autonomy, build tool): the `repo` query parameter, or the only repository,
  preselects one.
- Base branch input (default `main`) as today.
- Request textarea with an `Insert template` button that fills an empty request with a skeleton (what to change,
  acceptance criteria as a numbered list, constraints); it does nothing when the request is not empty. A hint says
  numbered acceptance criteria become the plan's checklist.
- Worker as three radio cards: `Server default`, `local`, `docker`.
- `Start run` (Ctrl+Enter in the request also submits). Errors from the API show under the form as today.
- Side panel **What will happen**: the nine stages, with `asks you` on the stages whose approval the chosen
  repository requires. The UI mirrors `sdlc_contract.human.required_approvals`: supervised asks plan, tests and
  pre-PR; standard plan and pre-PR; autonomous none; `optional_gates.approve_tests` adds tests;
  `optional_gates.approve_plan: false` removes plan. A comment in the function names the Python source to keep them
  in sync. Questions and escalations are mentioned as possible pauses.

## Work item page (`/work-items/:id`)

- Header: work item number, repository, title (the first job's request title), branch, and the PR link when a run
  has one.
- Two columns: **Jobs on this branch** (one card per job: number and kind, status tag, entry stage, request, links
  to its runs) followed by the follow-up form (for the latest run, when it ended `DONE` or `FAILED`); and the
  **Mailbox** panel (messages with their status, the composer).

## Shared helpers (pure functions, unit-tested)

- `runTitle(request: string): string` — the first non-empty line, at most 120 characters with an ellipsis.
- `pipelineSteps(run: RunOut): PipelineStep[]` — one entry per stage of `PIPELINE`: `state` (`passed`, `failed`,
  `running`, `waiting`, `todo`), the latest attempt's summary and duration, and the attempt count. `waiting` is the
  current stage of a run in `AWAITING_APPROVAL`, `AWAITING_INPUT`, `ESCALATED` or `PAUSED`; a `running` stage row
  of an ended run counts as `failed`.
- `elapsed(from: string, to?: string | null, now?: Date): string` — "45 s", "14 min", "2 h 5 min".
- `expectedApprovals(repo: RepositoryOut): Set<RequestKind>` — the mirror described above.
- Status tags keep `statusSeverity` (`shared/status.ts`); the Aura preset maps its severities to the status colours.

## Testing

- Vitest: the helpers (every branch above), the shell (menu entries, badge, `aria-current`), the Overview (each
  section from fixtures, empty states, hostile text as text), the run page (banner, stepper, log filters, follow
  toggle), the approval page (decision panel present when pending, outcome when decided), new run (preselection,
  template, expected approvals, submit body), and the work item page. Existing specs are updated to the new
  markup, not deleted.
- Playwright: the M6 scenario keeps passing, with its selectors updated (repository radio cards, `h1` headings,
  the stepper instead of the stage table).

## Out of scope

Dark mode, keyboard shortcuts for decisions, a work-item list, prompt-file hashes in the UI, the UI for sub-projects
B to D (pipeline types, operator decisions, k8s), and any backend change.
