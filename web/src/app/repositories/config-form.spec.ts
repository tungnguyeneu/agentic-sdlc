import { toConfig, toForm } from './config-form';

describe('config form', () => {
  it('reads server defaults from an empty config', () => {
    const form = toForm({});
    expect(form.coverageThreshold).toBe(0.9);
    expect(form.coverageBranches).toBe(false);
    expect(form.retryCaps).toEqual({
      plan: 3,
      tests: 3,
      build: 3,
      style: 3,
      coverage: 3,
      review: 3,
      sonar: 3,
      global: 6,
      change_rounds: 3,
    });
    expect(form.maxTokens).toBe(2_000_000);
    expect([form.triage, form.approveTests, form.approvePlan, form.sonarKey]).toEqual([false, false, true, '']);
  });

  it('keeps keys the form does not edit', () => {
    const config = toConfig(toForm({}), { formatter: 'spotless', x: 1 });
    expect(config['formatter']).toBe('spotless');
    expect(config['x']).toBe(1);
    expect((config['coverage'] as Record<string, unknown>)['threshold']).toBe(0.9);
  });

  it('round-trips a full config', () => {
    const full = {
      stack: 'java',
      formatter: 'none',
      coverage: { mode: 'diff', threshold: 0.8, branches: true },
      retry_caps: { plan: 1, tests: 2, build: 3, style: 4, coverage: 5, review: 6, sonar: 7, global: 8, change_rounds: 2 },
      budgets: { max_tokens: 500000 },
      sonar: { project_key: 'sample' },
      optional_gates: { triage: true, approve_tests: true, approve_plan: false },
    };
    expect(toConfig(toForm(full), full)).toEqual(full);
  });

  it('drops an empty Sonar key', () => {
    const form = { ...toForm({ sonar: { project_key: 'a' } }), sonarKey: '' };
    expect(toConfig(form, { sonar: { project_key: 'a' } })['sonar']).toEqual({});
  });
});
