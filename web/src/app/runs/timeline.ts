import { Stage, StageOut } from '../api/models';

export interface TimelineRow {
  stage: Stage;
  attempt: number;
  status: StageOut['status'];
  summary: string | null;
  tokens: number | null;
  cost: number | null;
}

/** One row per stage result, in the order they ran (retries and re-entries included). */
export function timelineRows(stages: StageOut[]): TimelineRow[] {
  return stages.map((s) => ({
    stage: s.stage,
    attempt: s.attempt,
    status: s.status,
    summary: s.summary,
    tokens: s.input_tokens === null && s.output_tokens === null ? null : (s.input_tokens ?? 0) + (s.output_tokens ?? 0),
    cost: s.cost_usd,
  }));
}
