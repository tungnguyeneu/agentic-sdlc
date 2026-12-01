import { Routes } from '@angular/router';

export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'runs' },
  { path: 'runs', loadComponent: () => import('./runs/runs-list').then((m) => m.RunsList) },
  { path: 'runs/new', loadComponent: () => import('./runs/new-run').then((m) => m.NewRun) },
  { path: 'runs/:id', loadComponent: () => import('./runs/run-page').then((m) => m.RunPage) },
];
