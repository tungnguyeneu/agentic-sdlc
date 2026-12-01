import { Routes } from '@angular/router';

export const routes: Routes = [
  { path: '', pathMatch: 'full', loadComponent: () => import('./overview/overview').then((m) => m.Overview) },
  { path: 'runs', loadComponent: () => import('./runs/runs-list').then((m) => m.RunsList) },
  { path: 'runs/new', loadComponent: () => import('./runs/new-run').then((m) => m.NewRun) },
  { path: 'runs/:id', loadComponent: () => import('./runs/run-page').then((m) => m.RunPage) },
  {
    path: 'work-items/:id',
    loadComponent: () => import('./work-items/work-item-page').then((m) => m.WorkItemPage),
  },
  {
    path: 'repositories',
    loadComponent: () => import('./repositories/repositories-list').then((m) => m.RepositoriesList),
  },
  {
    path: 'repositories/:id',
    loadComponent: () => import('./repositories/repository-settings').then((m) => m.RepositorySettings),
  },
  { path: 'approvals', loadComponent: () => import('./approvals/inbox').then((m) => m.Inbox) },
  { path: 'approvals/:id', loadComponent: () => import('./approvals/approval-page').then((m) => m.ApprovalPage) },
];
