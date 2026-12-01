import { RunStatus } from '../api/models';

export type Severity = 'success' | 'info' | 'warn' | 'danger' | 'secondary' | 'contrast';

export function statusSeverity(status: RunStatus): Severity {
  switch (status) {
    case 'DONE':
    case 'PR_OPEN':
      return 'success';
    case 'FAILED':
    case 'INTERRUPTED':
      return 'danger';
    case 'AWAITING_APPROVAL':
    case 'AWAITING_INPUT':
    case 'ESCALATED':
      return 'warn';
    case 'CANCELLED':
    case 'PARKED':
      return 'secondary';
    default:
      return 'info';
  }
}
