import { HttpErrorResponse } from '@angular/common/http';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { EditorComponent } from 'ngx-monaco-editor-v2';
import { of, throwError } from 'rxjs';

import { MonacoStubs } from '../../testing/monaco-stubs';
import { ApiService } from '../api/api.service';
import { RepositoryOut } from '../api/models';
import { RepositorySettings } from './repository-settings';

const repo: RepositoryOut = {
  id: 1,
  name: 'sample',
  url: 'file:///r.git',
  stack: 'java',
  build_tool: null,
  autonomy_level: 'supervised',
  config: { formatter: 'spotless' },
  created_at: '2026-12-01T10:00:00Z',
};

async function render(update: () => unknown) {
  const api = { repository: () => of(repo), updateRepository: vi.fn((_id: number, _body: unknown) => update()) };
  TestBed.configureTestingModule({
    imports: [RepositorySettings],
    providers: [provideRouter([]), { provide: ApiService, useValue: api }],
  });
  TestBed.overrideComponent(RepositorySettings, {
    remove: { imports: [EditorComponent] },
    add: { imports: MonacoStubs },
  });
  const fixture = TestBed.createComponent(RepositorySettings);
  fixture.componentRef.setInput('id', '1');
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return { fixture, api, el: fixture.nativeElement as HTMLElement };
}

describe('RepositorySettings', () => {
  it('shows a 422 detail and keeps the form', async () => {
    const error = new HttpErrorResponse({ status: 422, error: { detail: 'coverage.threshold: too big' } });
    const { fixture, api, el } = await render(() => throwError(() => error));
    fixture.componentInstance.form.coverageThreshold = 0.95;
    fixture.componentInstance.save();
    fixture.detectChanges();
    expect(api.updateRepository).toHaveBeenCalledTimes(1);
    const body = api.updateRepository.mock.calls[0][1] as { config: { formatter: string; coverage: { threshold: number } } };
    expect(body.config.formatter).toBe('spotless');
    expect(body.config.coverage.threshold).toBe(0.95);
    expect(el.textContent).toContain('coverage.threshold: too big');
    expect(fixture.componentInstance.form.coverageThreshold).toBe(0.95);
  });

  it('refuses invalid advanced JSON locally', async () => {
    const { fixture, api, el } = await render(() => of(repo));
    fixture.componentInstance.advanced = '{ not json';
    fixture.componentInstance.save();
    fixture.detectChanges();
    expect(api.updateRepository).not.toHaveBeenCalled();
    expect(el.textContent).toContain('Invalid JSON');
  });
});
