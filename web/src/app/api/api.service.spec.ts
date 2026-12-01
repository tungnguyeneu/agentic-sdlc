import { HttpErrorResponse, provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { ApiService, apiError } from './api.service';

describe('ApiService', () => {
  let api: ApiService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting()] });
    api = TestBed.inject(ApiService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('posts a decision', () => {
    api.decide(4, { decision: 'approve', comment: 'ok' }).subscribe();
    const req = http.expectOne('/api/approvals/4/decision');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({ decision: 'approve', comment: 'ok' });
    req.flush({});
  });

  it('reads an artifact version as text', () => {
    let text = '';
    api.artifactText(1, 'plan.json', 2).subscribe((t) => (text = t));
    const req = http.expectOne('/api/runs/1/artifacts/plan.json?version=2');
    expect(req.request.responseType).toBe('text');
    req.flush('{"title": "x"}');
    expect(text).toBe('{"title": "x"}');
  });

  it('omits unset query parameters', () => {
    api.approvals('pending').subscribe();
    http.expectOne('/api/approvals?status=pending').flush([]);
  });
});

describe('apiError', () => {
  it('reads the server detail', () => {
    expect(apiError(new HttpErrorResponse({ status: 422, error: { detail: [{ msg: 'bad' }] } }))).toBe('bad');
    expect(apiError(new HttpErrorResponse({ status: 409, error: { detail: 'x' } }))).toBe('x');
    expect(apiError(new HttpErrorResponse({ status: 0, error: new ProgressEvent('error') }))).toBe('HTTP 0');
  });
});
