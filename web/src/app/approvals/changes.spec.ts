import { ChangesError, ChangedFile, languageFor, orderFiles, parseChanges } from './changes';

const file = (path: string, extra: Partial<ChangedFile> = {}): ChangedFile => ({
  path,
  status: 'modified',
  binary: false,
  truncated: false,
  flagged: false,
  original: 'a',
  modified: 'b',
  ...extra,
});

describe('changes', () => {
  it('parses the worker shape', () => {
    const set = parseChanges({ base: 'b', head: 'h', files: [file('src/A.java')] });
    expect(set.files[0].path).toBe('src/A.java');
    expect(() => parseChanges({ base: 'b', head: 'h' })).toThrow(ChangesError);
    expect(() => parseChanges({ base: 'b', head: 'h', files: [{ ...file('x'), status: 'renamed' }] })).toThrow(
      ChangesError,
    );
    expect(() => parseChanges(null)).toThrow(ChangesError);
  });

  it('puts flagged build files first', () => {
    const ordered = orderFiles([file('src/A.java'), file('build.gradle', { flagged: true }), file('README.md')]);
    expect(ordered.map((f) => f.path)).toEqual(['build.gradle', 'README.md', 'src/A.java']);
  });

  it('picks a Monaco language from the extension', () => {
    expect(languageFor('build.gradle')).toBe('groovy');
    expect(languageFor('src/main/java/App.java')).toBe('java');
    expect(languageFor('pom.xml')).toBe('xml');
    expect(languageFor('.sdlc/plan.json')).toBe('json');
    expect(languageFor('a.yml')).toBe('yaml');
    expect(languageFor('README.md')).toBe('markdown');
    expect(languageFor('build.gradle.kts')).toBe('kotlin');
    expect(languageFor('application.properties')).toBe('properties');
    expect(languageFor('x.unknown')).toBe('plaintext');
  });
});
