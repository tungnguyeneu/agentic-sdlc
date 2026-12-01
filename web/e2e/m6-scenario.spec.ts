import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { Page, expect, test } from '@playwright/test';

// The M6 scenario, driven entirely from the browser (roadmap M7 "done when").
const HOSTILE = 'add x <img src=x onerror=alert(1)>';

async function openPendingApproval(page: Page, heading: string): Promise<void> {
  const link = page.getByRole('link', { name: 'Open pending approval' });
  await expect(link).toBeVisible();
  await link.click();
  await expect(page.getByRole('heading', { level: 1 })).toContainText(heading);
}

test('M6 scenario from the browser', async ({ page }) => {
  const dialogs: string[] = [];
  page.on('dialog', (d) => {
    dialogs.push(d.message());
    void d.dismiss();
  });
  const remote = readFileSync(join(__dirname, '.work', 'remote-url'), 'utf8').trim();

  // 1. Register the repository (supervised).
  await page.goto('/repositories');
  await page.getByRole('button', { name: 'Register repository' }).click();
  await page.locator('#name').fill('sample');
  await page.locator('#url').fill(remote);
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  await expect(page.getByRole('link', { name: 'sample' })).toBeVisible();

  // 1b. Repository settings: turn on the always-approve-tests gate and save; the reload shows it saved.
  await page.getByRole('link', { name: 'sample' }).click();
  await page.locator('p-checkbox[inputid="approveTests"]').click();
  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.getByText('Saved.')).toBeVisible();
  await page.reload();
  await expect(page.locator('#approveTests')).toBeChecked();

  // 2. Start a run; logs stream in; hostile request text is shown as text.
  await page.goto('/runs/new');
  await page.getByRole('radio', { name: /sample/ }).check();
  await page.locator('#request').fill(HOSTILE);
  await page.getByRole('button', { name: 'Start run' }).click();
  await expect(page).toHaveURL(/\/runs\/\d+$/);
  await expect(page.locator('pre.request')).toHaveText(HOSTILE);
  await expect(page.locator('.logs .line').first()).toBeVisible();

  // 3. The inbox badge counts the plan approval; request changes with re-entry plan.
  await expect(page.locator('p-badge')).toHaveText('1');

  // 3a. Phone width (320 px): the Overview lists it and fits without sideways scrolling.
  const runUrl = page.url();
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto('/');
  await expect(page.locator('.need')).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.goto(runUrl);
  await openPendingApproval(page, 'Plan approval');
  await expect(page.locator('#re-plan')).toBeChecked();
  await page.locator('#comment').fill('again');
  await page.getByRole('button', { name: 'Request changes' }).click();
  await expect(page).toHaveURL(/\/runs\/\d+$/);

  // 4. A new plan approval: approve. Then the tests approval lists the test files: approve.
  await openPendingApproval(page, 'Plan approval');
  await page.getByRole('button', { name: 'Approve' }).click();
  await openPendingApproval(page, 'Tests approval');
  await expect(page.locator('.file', { hasText: '.sdlc/dummy/tests.md' })).toBeVisible();
  await page.getByRole('button', { name: 'Approve' }).click();

  // 5. Pre-PR: a Monaco diff, a line comment, request changes at implement; then approve.
  await openPendingApproval(page, 'Pre-PR approval');
  await page.locator('.file', { hasText: '.sdlc/dummy/implement.md' }).click();
  const diff = page.locator('.monaco-diff-editor');
  await expect(diff).toBeVisible();
  const editor = await diff.elementHandle();
  await page.locator('.monaco-diff-editor .modified .view-line').first().click();
  await page.locator('input.line-comment').fill('nit: wording');
  await page.waitForTimeout(1500); // the editor must survive typing and polling (it was rebuilt on each tick)
  expect(await editor!.evaluate((node) => node.isConnected)).toBe(true);
  await page.getByRole('button', { name: 'Comment on line' }).click();
  await expect(page.locator('.comment-list')).toContainText('.sdlc/dummy/implement.md:1');
  await expect(page.locator('#re-implement')).toBeChecked();
  await page.getByRole('button', { name: 'Request changes' }).click();
  await openPendingApproval(page, 'Pre-PR approval');
  await expect(page.locator('pre.pr-text')).toContainText('## Acceptance criteria');
  await page.getByRole('button', { name: 'Approve' }).click();

  // 6. The run ends DONE; no Git API token here, so no PR is opened.
  await expect(page.locator('h1 p-tag')).toHaveText('DONE');
  await expect(page.locator('details.attempts')).toContainText('no PR opened');
  expect(dialogs).toEqual([]);
});
