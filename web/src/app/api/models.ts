// Mirrors sdlc_control_plane/api/schemas.py and sdlc_contract/human.py. Keep in sync with the public API.

export const PIPELINE = ['plan', 'tests', 'implement', 'build', 'style', 'coverage', 'review', 'sonar', 'pr'] as const;
export type Stage = (typeof PIPELINE)[number];

export type RunStatus =
  | 'QUEUED'
  | 'RUNNING'
  | 'AWAITING_APPROVAL'
  | 'AWAITING_INPUT'
  | 'ESCALATED'
  | 'PAUSED'
  | 'PARKED'
  | 'PR_OPEN'
  | 'DONE'
  | 'FAILED'
  | 'CANCELLED'
  | 'INTERRUPTED';

export const ENDED: readonly RunStatus[] = ['DONE', 'FAILED', 'CANCELLED', 'INTERRUPTED', 'PARKED'];
export const CANCELLABLE: readonly RunStatus[] = [
  'QUEUED',
  'AWAITING_APPROVAL',
  'AWAITING_INPUT',
  'ESCALATED',
  'PARKED',
];

export interface StageOut {
  stage: Stage;
  attempt: number;
  status: 'running' | 'passed' | 'failed';
  summary: string | null;
  checkpoint_sha: string | null;
  started_at: string;
  ended_at: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
}

export interface RunOut {
  id: number;
  job_id: number;
  work_item_id: number;
  repository_id: number;
  status: RunStatus;
  current_stage: Stage | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  stages: StageOut[];
  pr_url: string | null;
  pending_approval_id: number | null;
  request_text: string;
  run_branch: string | null;
  repository_name: string;
  job_kind: string;
  launcher: Launcher;
}

/** Where a run's worker runs: a local subprocess (dev) or a container. Omitted: the server default. */
export type Launcher = 'local' | 'docker';
export const LAUNCHERS: readonly Launcher[] = ['local', 'docker'];

export type MessageType = 'info' | 'instruction' | 'pause' | 'resume' | 'cancel';
export const MESSAGE_TYPES: readonly MessageType[] = ['info', 'instruction', 'pause', 'resume', 'cancel'];
export const BODY_REQUIRED: readonly MessageType[] = ['info', 'instruction'];
export const MAX_MESSAGE_CHARS = 20000;
export type MessageStatus = 'pending' | 'delivered' | 'applied' | 'rejected';

export interface MessageIn {
  type: MessageType;
  body: string;
}

export interface MessageOut {
  id: number;
  work_item_id: number;
  run_id: number | null;
  type: MessageType;
  body: string;
  sender: string;
  status: MessageStatus;
  note: string | null;
  created_at: string;
  delivered_at: string | null;
  settled_at: string | null;
}

export const FOLLOW_UP_ENTRY: readonly Stage[] = ['plan', 'tests', 'implement'];

export interface FollowUpIn {
  request_text: string;
  entry_stage: Stage;
  launcher?: Launcher;
}

export interface JobOut {
  id: number;
  kind: string;
  request_text: string;
  entry_stage: Stage;
  status: RunStatus;
  created_at: string;
  run_ids: number[];
}

export interface WorkItemOut {
  id: number;
  repository_id: number;
  base_branch: string;
  branch: string | null;
  pr_url: string | null;
  jobs: JobOut[];
}

export interface RunCreate {
  repository_id: number;
  base_branch?: string;
  request_text: string;
  launcher?: Launcher;
}

export type RequestKind = 'plan' | 'tests' | 'pre_pr' | 'question' | 'escalation' | 'manual_fix';
export type Decision =
  | 'approve'
  | 'edit'
  | 'request_changes'
  | 'reject'
  | 'abort'
  | 'answer'
  | 'retry'
  | 'fix_by_hand'
  | 'resume';
export type RequestStatus = 'pending' | 'decided' | 'expired' | 'cancelled';

export interface InlineCommentIn {
  text: string;
  file?: string | null;
  line?: number | null;
  criterion?: string | null;
}

export interface ArtifactRef {
  name: string;
  version: number;
}

export interface ApprovalOut {
  id: number;
  run_id: number;
  stage: Stage;
  kind: RequestKind;
  status: RequestStatus;
  summary: string;
  options: Decision[];
  allowed_reentry: Partial<Record<Decision, Stage[]>>;
  artifacts: ArtifactRef[];
  checkpoint_sha: string | null;
  suggested_reentry: Stage | null;
  question: string | null;
  choices: string[];
  requested_at: string;
  expires_at: string;
  decided_by: string | null;
  decided_at: string | null;
  decision: Decision | null;
  comment: string | null;
  reentry_stage: Stage | null;
  inline_comments: InlineCommentIn[];
  plan: Record<string, unknown> | null;
  answer: string | null;
}

export interface DecisionIn {
  decision: Decision;
  comment?: string;
  reentry_stage?: Stage | null;
  inline_comments?: InlineCommentIn[];
  plan?: Record<string, unknown> | null;
  answer?: string | null;
}

export interface ArtifactOut {
  name: string;
  version: number;
  sha256: string;
  created_at: string;
}

export type Autonomy = 'supervised' | 'standard' | 'autonomous';

export interface RepositoryOut {
  id: number;
  name: string;
  url: string;
  stack: string;
  build_tool: 'gradle' | 'maven' | null;
  autonomy_level: Autonomy;
  config: Record<string, unknown>;
  created_at: string;
}

export interface RepositoryCreate {
  name: string;
  url: string;
  autonomy_level?: Autonomy;
  build_tool?: 'gradle' | 'maven' | null;
  config?: Record<string, unknown>;
}

export interface RepositoryUpdate {
  autonomy_level?: Autonomy;
  build_tool?: 'gradle' | 'maven' | null;
  config?: Record<string, unknown>;
}

export interface LogLine {
  id: number;
  ts: string;
  stage: Stage | null;
  level: string;
  text: string;
}

export interface RunState {
  status: RunStatus;
  current_stage: Stage | null;
  pending_approval_id: number | null;
  pr_url: string | null;
}
