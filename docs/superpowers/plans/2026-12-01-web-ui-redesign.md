# Web UI redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rework the Angular UI into the five approved screens (Overview, Run, Approval, New run, Work item) with a
top bar, without backend changes or new packages.

**Architecture:** Pure view helpers in `web/src/app/shared/run-view.ts` feed every page. Design tokens live once in
`web/src/styles.scss` as `--sdlc-*` custom properties plus an Aura `definePreset` in `app.config.ts`. Each page keeps
its route and its child components (decision form, plan review, changes review, mailbox panel, follow-up form,
artifact viewer); only layout and the new Overview page are new.

**Tech Stack:** Angular 22 (standalone, signals), PrimeNG + `@primeuix/themes` Aura, Vitest, Playwright.

**Spec:** docs/superpowers/specs/2026-12-01-web-ui-redesign-design.md

## Global Constraints

- No new npm packages, no web fonts, no new external services, no backend change.
- Font stacks: `system-ui, sans-serif`; `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`.
- Colours exactly as the spec's "Visual language" section; every state also has a text label.
- Untrusted text only through interpolation (`{{ }}`), never `[innerHTML]`.
- Real `<a>`/`<button>`, labelled inputs, `aria-current="page"` on the active menu link, targets ≥ 40 px.
- Phone width: top bar wraps; side columns stack under the main column (`flex-wrap: wrap`, main
  `flex: 999 1 560px; min-width: 0`, side `flex: 1 1 320px`).
- Commands: `cd web && npx ng test --watch=false`, `npx ng build`, `npm run e2e` (no linter is set up for `web/`;
  the build's strict type check is the gate).

## Review Focus

- A run whose stages list holds retries and re-entries (two `implement` rows, the later one passed): the stepper
  shows the latest attempt and "attempt 2", never the stale failure (Task 1, `pipelineSteps` retry test).
- A run that ended `FAILED` while a stage row is still `running` (worker crash): that tile shows failed, not a
  spinner forever (Task 1, `ended run with running row` test).
- A pending approval whose run is not among the latest 50 runs: the Overview card still renders with `run #N` and a
  working link, not a blank or an error (Task 3, `approval for an unknown run` test).
- A request text that is blank on the first lines, very long, or hostile HTML: the title is the first non-empty
  line, cut at 120 characters, rendered as text (Task 1 `runTitle` tests; Task 3 hostile-text test).
- The user scrolls up in the live log to read, while lines keep arriving: the box does not jump back to the bottom
  until they scroll down or tick Follow (Task 4, follow-toggle test).

---

### Task 1: View helpers

**Files:**
- Create: `web/src/app/shared/run-view.ts`
- Test: `web/src/app/shared/run-view.spec.ts`

**Interfaces:**
- Produces:
  - `runTitle(request: string): string`
  - `type StepState = 'passed' | 'failed' | 'running' | 'waiting' | 'todo'`
  - `interface PipelineStep { stage: Stage; state: StepState; summary: string; duration: string; attempts: number }`
  - `pipelineSteps(run: RunOut, now?: Date): PipelineStep[]`
  - `elapsed(from: string, to?: string | null, now?: Date): string`
  - `expectedApprovals(repo: RepositoryOut): Set<RequestKind>`
  - `const WAITING: readonly RunStatus[] = ['AWAITING_APPROVAL', 'AWAITING_INPUT', 'ESCALATED', 'PAUSED']`
  - `const APPROVAL_STAGE: Record<'plan' | 'tests' | 'pre_pr', Stage> = { plan: 'plan', tests: 'tests', pre_pr: 'pr' }`

- [ ] **Step 1: Write the failing tests** (`run-view.spec.ts`)
  - `runTitle('\n\n  Add x\nmore')` → `'Add x'`; a 200-char line → 120 chars ending with `…`; `''` → `'(no request)'`.
  - `elapsed('2026-12-01T10:00:00Z', '2026-12-01T10:00:45Z')` → `'45 s'`; 14 min → `'14 min'`; 125 min →
    `'2 h 5 min'`; `to` null uses `now`.
  - `pipelineSteps`: nine entries in `PIPELINE` order; a `passed` plan row → `passed` with its summary's first line
    (≤ 80 chars) and duration; no row → `todo`, summary `''`; retry: rows `implement failed (attempt 1)`, `implement
    passed (attempt 2)` → `passed`, `attempts: 2`; run `AWAITING_APPROVAL` with `current_stage: 'pr'` and a `running`
    pr row → `waiting`; run `FAILED` with a `running` tests row → `failed`; run `RUNNING` with a running row →
    `running`.
  - `expectedApprovals`: supervised → plan, tests, pre_pr; standard → plan, pre_pr; autonomous → none; standard
    with `config.optional_gates.approve_tests: true` adds tests; with `approve_plan: false` removes plan; unknown
    level → supervised.
- [ ] **Step 2: Run** `cd web && npx ng test --watch=false` — Expected: FAIL, cannot resolve `./run-view`.
- [ ] **Step 3: Implement `run-view.ts`.** Latest attempt = last row for the stage in `run.stages` order. Duration
  = `elapsed(started_at, ended_at)` (running rows use now). `expectedApprovals` carries the comment
  `// Mirrors sdlc_contract.human.required_approvals: keep in sync.`
- [ ] **Step 4: Run** the same command — Expected: PASS (all specs).
- [ ] **Step 5: Commit** `feat(web): view helpers for titles, pipeline steps, durations and expected approvals`

### Task 2: Theme, tokens and the top bar

**Files:**
- Modify: `web/src/styles.scss`, `web/src/app/app.config.ts`, `web/src/app/shell/shell.ts`,
  `web/src/app/app.routes.ts`, `web/src/app/shell/shell.spec.ts`
- Create: `web/src/app/theme.ts` (the Aura preset)

**Interfaces:**
- Produces: CSS custom properties `--sdlc-ground #F6F7F9`, `--sdlc-card #FFFFFF`, `--sdlc-border #E3E6EB`,
  `--sdlc-text #14171F`, `--sdlc-muted #5B6270`, `--sdlc-primary #2F5BEA`, `--sdlc-mono` (the mono stack),
  `--sdlc-radius 12px`; global classes `.card` (white, border, radius, padding 16px 18px), `.page` (max-width
  1320px, centred, padding 24px), `.cols` (wrapping two-column row), `.col-main`, `.col-side`, `.muted`,
  `.mono`. `SdlcPreset` exported from `theme.ts` (`definePreset(Aura, { semantic: { primary: {...} } })`, primary
  500 = `#2F5BEA`).
- Route `''` loads `Overview` from `./overview/overview` (Task 3 creates it; this task adds a placeholder component
  in that file that Task 3 replaces).

- [ ] **Step 1: Update `shell.spec.ts`**: renders links `Overview` (`href="/"`), `Runs`, `Approvals`,
  `Repositories`, and `New run` (`href="/runs/new"`); the badge shows the pending count (existing test kept);
  the link for the current URL has `aria-current="page"` (router at `/runs` → the Runs link).
- [ ] **Step 2: Run** `npx ng test --watch=false` — Expected: FAIL (no Overview link, no `aria-current`).
- [ ] **Step 3: Implement** the top bar (`header.topbar` > `nav[aria-label=Main]`), `routerLinkActive="active"`
  with `ariaCurrentWhenActive="page"`, `[routerLinkActiveOptions]="{ exact: true }"` on Overview; tokens and
  global classes in `styles.scss`; `providePrimeNG({ theme: { preset: SdlcPreset } })`; routes: `''` → Overview
  (no redirect).
- [ ] **Step 4: Run** the tests — Expected: PASS. Run `npx ng build` — Expected: success.
- [ ] **Step 5: Commit** `feat(web): top bar, design tokens and theme preset`

### Task 3: Overview page

**Files:**
- Create/replace: `web/src/app/overview/overview.ts`
- Test: `web/src/app/overview/overview.spec.ts`

**Interfaces:**
- Consumes: `runTitle`, `pipelineSteps`, `elapsed` (Task 1); `ApiService.approvals('pending')`,
  `ApiService.runs()`, `ApiService.repositories()`; `KIND_LABELS` from `approvals/approval-page.ts`;
  `ENDED` from `api/models.ts`; `INBOX_POLL_MS` from `shell/shell.ts`.
- Produces: `Overview` component; `ACTION_LABELS: Record<RequestKind, string>` = plan `Review plan`, tests
  `Review tests`, pre_pr `Review changes`, question `Answer`, escalation `Resolve`, manual_fix `Resolve`.

- [ ] **Step 1: Write `overview.spec.ts`** (ApiService stub returning fixtures):
  - "Needs you": one `.need` per pending approval; text contains the kind label, `run #6 · spring-sample · local`,
    `waiting`, and the action link `Review changes` with `href="/approvals/14"`.
  - approval for an unknown run (run id 99 not in runs) → card shows `run #99` and `Open run` links to `/runs/99`.
  - "Active runs": only non-ended runs, each `a.active-run` links to `/runs/:id` and holds nine `.seg` elements.
  - "Recently finished": at most eight `.finished` rows; a FAILED one shows the first line of its error; a DONE
    one with `pr_url` has an `a.pr-link`.
  - "Repositories": one `.repo` per repository with `Start run` → `/runs/new?repo=2`.
  - empty states: with no data, the texts `Nothing waits for you.`, `No active runs.`, `No finished runs yet.`,
    `No repositories yet.`
  - hostile request text `<img src=x onerror=alert(1)>` appears as text and creates no `img`.
- [ ] **Step 2: Run** `npx ng test --watch=false` — Expected: FAIL.
- [ ] **Step 3: Implement** `Overview`: one `timer(0, INBOX_POLL_MS)` + `forkJoin` of the three calls, each with
  `catchError(() => of([]))`, into signals; computed sections; section headings `h2` (`Needs you`, `Active runs`,
  `Recently finished`, `Repositories`); page heading `h1` `Overview` with the counts line.
- [ ] **Step 4: Run** the tests — Expected: PASS.
- [ ] **Step 5: Commit** `feat(web): overview page (needs you, active runs, recently finished, repositories)`

### Task 4: Run page

**Files:**
- Modify: `web/src/app/runs/run-page.ts`, `web/src/app/runs/run-page.spec.ts`

**Interfaces:**
- Consumes: `runTitle`, `pipelineSteps`, `elapsed`, `PipelineStep` (Task 1); `timelineRows` (existing).
- Produces: classes used by e2e: `h1 p-tag` (status), `pre.request`, `.logs .line`, `.stepper .step`,
  `.approval-banner`, `a.approval-link` (text `Open pending approval`), `details.attempts table`.

- [ ] **Step 1: Update `run-page.spec.ts`** (keep all existing tests, adjust selectors) and add:
  - the `h1` contains `runTitle(request_text)` and a `p-tag` with the status.
  - `.stepper .step` count is 9; the `pr` step of a run `AWAITING_APPROVAL` has class `waiting`.
  - with `pending_approval_id: 7` the `.approval-banner` contains `a.approval-link[href="/approvals/7"]`.
  - log filter: two lines (stage `plan` info, stage `implement` warning); clicking the `Warnings` chip leaves one
    `.logs .line`; clicking `plan` leaves the plan line; `All` shows both.
  - follow toggle: `#follow` is checked by default; `onScroll` with a box not at the bottom unchecks it; at the
    bottom checks it again.
  - breadcrumb link `Work item #5` → `/work-items/5`.
- [ ] **Step 2: Run** — Expected: FAIL on the new tests.
- [ ] **Step 3: Implement** the layout from the spec: breadcrumb, header (`h1` title + tag, meta line, actions),
  banner, error box, stepper (`ol.stepper > li.step.<state>`), `details.attempts` with the existing table, then
  `.cols`: dark `.log-panel` (filter chips as `button` with `aria-pressed`, `#follow` checkbox, `.logs`) and the
  side column (`pre.request`, artifacts as links opening the existing dialog, `sdlc-mailbox-panel`,
  `sdlc-follow-up-form` when allowed). `follow` is a signal; `onScroll` sets it; `scrollSoon` scrolls only when it
  is true; ticking it scrolls to the bottom.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `feat(web): run page with stepper, approval banner and filterable live log`

### Task 5: Approval page

**Files:**
- Modify: `web/src/app/approvals/approval-page.ts`, `web/src/app/approvals/approval-page.spec.ts`

**Interfaces:**
- Produces: `h1` holding the kind label and status tag; `aside.decision` (sticky) holding `pre.summary` and
  `sdlc-decision-form` or `.outcome`.

- [ ] **Step 1: Update `approval-page.spec.ts`**: heading is `h1` with the kind label; a pending approval renders
  `aside.decision sdlc-decision-form`; a decided one renders `aside.decision .outcome` and no form; the run link
  `Run 5` → `/runs/5`.
- [ ] **Step 2: Run** — Expected: FAIL (`h2`, no `aside.decision`).
- [ ] **Step 3: Implement**: header, then `.cols` with the review content in `.col-main` and `aside.decision`
  (`position: sticky; top: 16px; align-self: flex-start`) in `.col-side` (`flex: 1 1 360px; max-width: 440px`).
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `feat(web): approval page with a sticky decision panel`

### Task 6: New run page

**Files:**
- Modify: `web/src/app/runs/new-run.ts`
- Test: `web/src/app/runs/new-run.spec.ts` (new)

**Interfaces:**
- Consumes: `expectedApprovals`, `APPROVAL_STAGE` (Task 1); `PIPELINE`; `ActivatedRoute` query param `repo`.
- Produces: `REQUEST_TEMPLATE: string` (exported); inputs `input[name=repo]` radios with ids `repo-<id>`,
  `input[name=launcher]` radios with ids `launcher-default`, `launcher-local`, `launcher-docker`; `#request`.

- [ ] **Step 1: Write `new-run.spec.ts`**:
  - `?repo=2` preselects `#repo-2`; a single repository is preselected without the parameter.
  - `Insert template` fills an empty `#request` with `REQUEST_TEMPLATE`; with text present it changes nothing.
  - the "What will happen" list marks `asks you` on `plan` and `pr` for a standard repository, and on `pr` only
    when its config has `optional_gates: { approve_plan: false }`.
  - submitting with `launcher-docker` sends `{ repository_id: 2, base_branch: 'main', request_text: 'x',
    launcher: 'docker' }`; with `launcher-default` the body has no `launcher` key.
  - Ctrl+Enter in `#request` submits.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement**: radio cards (`label.choice` wrapping a native radio), `REQUEST_TEMPLATE` =
  `"What to change:\n\nAcceptance criteria:\n1. \n2. \n\nConstraints:\n"`, the side panel. `repositoryId`,
  `launcher` (`'default' | Launcher`) and `requestText` become signals or plain fields bound with `ngModel`.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `feat(web): new run with repository cards, request template and expected approvals`

### Task 7: Work item page

**Files:**
- Modify: `web/src/app/work-items/work-item-page.ts`
- Test: `web/src/app/work-items/work-item-page.spec.ts` (new)

**Interfaces:**
- Consumes: `runTitle` (Task 1), `ApiService.workItem`, `ApiService.repository`, `ApiService.run`,
  `MailboxPanel`, `FollowUpForm` (input `run: RunOut`).
- Produces: `h1` (title), `.job` cards with `a.run-link`, `a.pr-link`, `sdlc-mailbox-panel`, and
  `sdlc-follow-up-form` only when the latest run ended `DONE` or `FAILED`.

- [ ] **Step 1: Write `work-item-page.spec.ts`**: `h1` holds the first job's title; meta holds the repository name
  and branch; two jobs → two `.job` cards with links `/runs/6`, `/runs/8`; `a.pr-link` when `pr_url`; the mailbox
  panel is present; the follow-up form shows when the latest run (last id of the last job) is `DONE` and not when
  it is `RUNNING`.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement** the two-column layout; load the repository and the latest run after the work item.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `feat(web): work item page with jobs, mailbox and follow-up`

### Task 8: Lists, Playwright and docs

**Files:**
- Modify: `web/src/app/runs/runs-list.ts`, `web/src/app/approvals/inbox.ts`,
  `web/src/app/repositories/repositories-list.ts` (wrap in `.page`, `h1` headings, titles via `runTitle`),
  `web/e2e/m6-scenario.spec.ts`, `docs/architecture.md` (UI section and decision log), `docs/roadmap.md`

- [ ] **Step 1: Update the e2e scenario** to the new markup: repository choice by `#repo-<id>` label click (or
  `getByRole('radio', { name: /sample/ })`); approval heading `level: 1`; status `h1 p-tag`; the final check reads
  the `pr` step (`.stepper .step.pr`) or `details.attempts` text for `no PR opened`.
- [ ] **Step 2: Run** `cd web && npx ng build && npm run e2e` — Expected: 1 passed.
- [ ] **Step 3: Docs**: architecture UI section lists the five screens and the top bar; decision log line
  "2026-12-01 (UI): top bar, Overview home, stepper run page, sticky decision panel; system fonts, no new
  packages"; roadmap gets a "UI redesign — built" line.
- [ ] **Step 4: Full gate**: `npx ng test --watch=false`, `npx ng build`, `npm run e2e`, `uv run pytest -q`
  (unchanged backend, must stay green).
- [ ] **Step 5: Commit** `feat(web): lists in the new layout; e2e and docs for the redesign`
