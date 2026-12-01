// The repository config (architecture §13; sdlc_contract/repo_config.py) as form fields. Defaults mirror the server's.

export const RETRY_CAP_KEYS = [
  'plan',
  'tests',
  'build',
  'style',
  'coverage',
  'review',
  'sonar',
  'global',
  'change_rounds',
] as const;
export type RetryCapKey = (typeof RETRY_CAP_KEYS)[number];

export interface ConfigForm {
  coverageThreshold: number;
  coverageBranches: boolean;
  retryCaps: Record<RetryCapKey, number>;
  maxTokens: number;
  sonarKey: string;
  triage: boolean;
  approveTests: boolean;
  approvePlan: boolean;
}

type Obj = Record<string, unknown>;

const DEFAULT_CAPS: Record<RetryCapKey, number> = {
  plan: 3,
  tests: 3,
  build: 3,
  style: 3,
  coverage: 3,
  review: 3,
  sonar: 3,
  global: 6,
  change_rounds: 3,
};

function section(config: Obj, key: string): Obj {
  const value = config[key];
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? (value as Obj) : {};
}

function num(value: unknown, fallback: number): number {
  return typeof value === 'number' ? value : fallback;
}

export function toForm(config: Obj): ConfigForm {
  const coverage = section(config, 'coverage');
  const caps = section(config, 'retry_caps');
  const gates = section(config, 'optional_gates');
  const key = section(config, 'sonar')['project_key'];
  return {
    coverageThreshold: num(coverage['threshold'], 0.9),
    coverageBranches: coverage['branches'] === true,
    retryCaps: Object.fromEntries(RETRY_CAP_KEYS.map((k) => [k, num(caps[k], DEFAULT_CAPS[k])])) as Record<
      RetryCapKey,
      number
    >,
    maxTokens: num(section(config, 'budgets')['max_tokens'], 2_000_000),
    sonarKey: typeof key === 'string' ? key : '',
    triage: gates['triage'] === true,
    approveTests: gates['approve_tests'] === true,
    approvePlan: gates['approve_plan'] !== false,
  };
}

/** `base` with the form's fields written into it; keys the form does not edit are kept. */
export function toConfig(form: ConfigForm, base: Obj): Obj {
  const sonar: Obj = { ...section(base, 'sonar') };
  if (form.sonarKey.trim()) {
    sonar['project_key'] = form.sonarKey.trim();
  } else {
    delete sonar['project_key'];
  }
  return {
    ...base,
    coverage: { ...section(base, 'coverage'), threshold: form.coverageThreshold, branches: form.coverageBranches },
    retry_caps: { ...section(base, 'retry_caps'), ...form.retryCaps },
    budgets: { ...section(base, 'budgets'), max_tokens: form.maxTokens },
    sonar,
    optional_gates: {
      ...section(base, 'optional_gates'),
      triage: form.triage,
      approve_tests: form.approveTests,
      approve_plan: form.approvePlan,
    },
  };
}
