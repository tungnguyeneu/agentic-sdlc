import { defineConfig, devices } from '@playwright/test';

// The M6 scenario through the UI, against a throwaway control plane on 127.0.0.1:8199 (dev/ui_e2e_server.py).
export default defineConfig({
  testDir: './e2e',
  timeout: 120_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: { baseURL: 'http://127.0.0.1:8199', trace: 'retain-on-failure' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: 'npx ng build && cd .. && uv run python dev/ui_e2e_server.py --port 8199',
    url: 'http://127.0.0.1:8199/api/runs',
    reuseExistingServer: false,
    timeout: 180_000,
    stdout: 'ignore',
  },
});
