import { HttpClient, HttpErrorResponse, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import {
  ApprovalOut,
  ArtifactOut,
  DecisionIn,
  FollowUpIn,
  LogLine,
  MessageIn,
  MessageOut,
  RepositoryCreate,
  RepositoryOut,
  RepositoryUpdate,
  RequestStatus,
  RunCreate,
  RunOut,
  RunStatus,
  WorkItemOut,
} from './models';

/** The public API (`/api/...`): the UI's only contract with the control plane. */
@Injectable({ providedIn: 'root' })
export class ApiService {
  private readonly http = inject(HttpClient);

  runs(status?: RunStatus): Observable<RunOut[]> {
    return this.http.get<RunOut[]>('/api/runs', { params: params({ status }) });
  }

  run(id: number): Observable<RunOut> {
    return this.http.get<RunOut>(`/api/runs/${id}`);
  }

  createRun(body: RunCreate): Observable<RunOut> {
    return this.http.post<RunOut>('/api/runs', body);
  }

  cancelRun(id: number): Observable<RunOut> {
    return this.http.post<RunOut>(`/api/runs/${id}/cancel`, {});
  }

  logs(id: number, after = 0): Observable<LogLine[]> {
    return this.http.get<LogLine[]>(`/api/runs/${id}/logs`, { params: params({ after }) });
  }

  artifacts(id: number): Observable<ArtifactOut[]> {
    return this.http.get<ArtifactOut[]>(`/api/runs/${id}/artifacts`);
  }

  artifactText(id: number, name: string, version?: number): Observable<string> {
    return this.http.get(`/api/runs/${id}/artifacts/${encodeURIComponent(name)}`, {
      params: params({ version }),
      responseType: 'text',
    });
  }

  approvals(status?: RequestStatus, runId?: number): Observable<ApprovalOut[]> {
    return this.http.get<ApprovalOut[]>('/api/approvals', { params: params({ status, run_id: runId }) });
  }

  approval(id: number): Observable<ApprovalOut> {
    return this.http.get<ApprovalOut>(`/api/approvals/${id}`);
  }

  decide(id: number, body: DecisionIn): Observable<ApprovalOut> {
    return this.http.post<ApprovalOut>(`/api/approvals/${id}/decision`, body);
  }

  workItem(id: number): Observable<WorkItemOut> {
    return this.http.get<WorkItemOut>(`/api/work-items/${id}`);
  }

  createFollowUp(workItemId: number, body: FollowUpIn): Observable<RunOut> {
    return this.http.post<RunOut>(`/api/work-items/${workItemId}/jobs`, body);
  }

  messages(workItemId: number): Observable<MessageOut[]> {
    return this.http.get<MessageOut[]>(`/api/work-items/${workItemId}/messages`);
  }

  postMessage(workItemId: number, body: MessageIn): Observable<MessageOut> {
    return this.http.post<MessageOut>(`/api/work-items/${workItemId}/messages`, body);
  }

  repositories(): Observable<RepositoryOut[]> {
    return this.http.get<RepositoryOut[]>('/api/repositories');
  }

  repository(id: number): Observable<RepositoryOut> {
    return this.http.get<RepositoryOut>(`/api/repositories/${id}`);
  }

  createRepository(body: RepositoryCreate): Observable<RepositoryOut> {
    return this.http.post<RepositoryOut>('/api/repositories', body);
  }

  updateRepository(id: number, body: RepositoryUpdate): Observable<RepositoryOut> {
    return this.http.patch<RepositoryOut>(`/api/repositories/${id}`, body);
  }
}

function params(values: Record<string, string | number | undefined | null>): HttpParams {
  let p = new HttpParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== null) {
      p = p.set(key, String(value));
    }
  }
  return p;
}

/** The server's `detail` (a string, or the first validation error's message), else `HTTP <status>`. */
export function apiError(err: unknown): string {
  if (err instanceof HttpErrorResponse) {
    const detail = (err.error as { detail?: unknown } | null)?.detail;
    if (typeof detail === 'string') {
      return detail;
    }
    if (Array.isArray(detail) && detail.length > 0 && typeof detail[0]?.msg === 'string') {
      return detail[0].msg as string;
    }
    return `HTTP ${err.status}`;
  }
  return err instanceof Error ? err.message : String(err);
}
