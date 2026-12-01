// `changes.json` from the worker (M7 design decision 3): both texts of every changed file.

export type FileStatus = 'added' | 'modified' | 'deleted';

export interface ChangedFile {
  path: string;
  status: FileStatus;
  binary: boolean;
  truncated: boolean;
  flagged: boolean;
  original: string | null;
  modified: string | null;
}

export interface ChangeSet {
  base: string;
  head: string;
  files: ChangedFile[];
}

export class ChangesError extends Error {}

const STATUSES: readonly string[] = ['added', 'modified', 'deleted'];

function text(value: unknown, what: string): string | null {
  if (value === null || typeof value === 'string') {
    return value;
  }
  throw new ChangesError(`${what} must be text or null`);
}

export function parseChanges(json: unknown): ChangeSet {
  if (json === null || typeof json !== 'object') {
    throw new ChangesError('not an object');
  }
  const raw = json as Record<string, unknown>;
  if (!Array.isArray(raw['files'])) {
    throw new ChangesError('no files');
  }
  const files = (raw['files'] as unknown[]).map((item, i): ChangedFile => {
    const f = (item ?? {}) as Record<string, unknown>;
    if (typeof f['path'] !== 'string' || !STATUSES.includes(String(f['status']))) {
      throw new ChangesError(`file ${i}: bad path or status`);
    }
    return {
      path: f['path'],
      status: f['status'] as FileStatus,
      binary: f['binary'] === true,
      truncated: f['truncated'] === true,
      flagged: f['flagged'] === true,
      original: text(f['original'], `file ${i} original`),
      modified: text(f['modified'], `file ${i} modified`),
    };
  });
  return { base: String(raw['base'] ?? ''), head: String(raw['head'] ?? ''), files };
}

/** Build files (flagged) first, then by path. */
export function orderFiles(files: ChangedFile[]): ChangedFile[] {
  return [...files].sort((a, b) => Number(b.flagged) - Number(a.flagged) || a.path.localeCompare(b.path));
}

const LANGUAGES: [RegExp, string][] = [
  [/\.gradle\.kts$|\.kts?$/, 'kotlin'],
  [/\.gradle$/, 'groovy'],
  [/\.java$/, 'java'],
  [/\.xml$/, 'xml'],
  [/\.json$/, 'json'],
  [/\.ya?ml$/, 'yaml'],
  [/\.md$/, 'markdown'],
  [/\.properties$/, 'properties'],
];

export function languageFor(path: string): string {
  return LANGUAGES.find(([pattern]) => pattern.test(path))?.[1] ?? 'plaintext';
}
