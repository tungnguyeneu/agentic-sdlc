import { DatePipe } from '@angular/common';
import { Component, OnInit, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Button } from 'primeng/button';
import { Dialog } from 'primeng/dialog';
import { InputText } from 'primeng/inputtext';
import { Select } from 'primeng/select';
import { TableModule } from 'primeng/table';

import { ApiService, apiError } from '../api/api.service';
import { Autonomy, RepositoryOut } from '../api/models';

@Component({
  selector: 'sdlc-repositories-list',
  imports: [DatePipe, FormsModule, RouterLink, Button, Dialog, InputText, Select, TableModule],
  template: `
    <div class="page">
    <div class="bar">
      <h1>Repositories</h1>
      <p-button label="Register repository" icon="pi pi-plus" (onClick)="adding.set(true)" />
    </div>
    <p-table [value]="repositories()" size="small">
      <ng-template #header><tr><th>Name</th><th>URL</th><th>Autonomy</th><th>Created</th></tr></ng-template>
      <ng-template #body let-r>
        <tr>
          <td><a [routerLink]="['/repositories', r.id]">{{ r.name }}</a></td>
          <td><code>{{ r.url }}</code></td>
          <td>{{ r.autonomy_level }}</td>
          <td>{{ r.created_at | date: 'short' }}</td>
        </tr>
      </ng-template>
      <ng-template #emptymessage><tr><td colspan="4">No repositories yet.</td></tr></ng-template>
    </p-table>
    <p-dialog header="Register repository" [visible]="adding()" (visibleChange)="adding.set($event)" [modal]="true">
      <form class="form" (ngSubmit)="register()">
        <label for="name">Name</label>
        <input pInputText id="name" name="name" [(ngModel)]="name" />
        <label for="url">Clone URL</label>
        <input pInputText id="url" name="url" [(ngModel)]="url" />
        <label for="autonomy">Autonomy</label>
        <p-select inputId="autonomy" name="autonomy" [options]="autonomies" [(ngModel)]="autonomy" appendTo="body" />
        @if (error()) {
          <p class="error">{{ error() }}</p>
        }
        <p-button type="submit" label="Register" [disabled]="!name.trim() || !url.trim()" />
      </form>
    </p-dialog>
    </div>
  `,
  styles: `
    .bar { display: flex; justify-content: space-between; align-items: center; }
    .form { display: flex; flex-direction: column; gap: 0.5rem; width: 32rem; }
    .error { color: var(--p-red-600); }
  `,
})
export class RepositoriesList implements OnInit {
  private readonly api = inject(ApiService);
  readonly repositories = signal<RepositoryOut[]>([]);
  readonly adding = signal(false);
  readonly error = signal('');
  readonly autonomies: Autonomy[] = ['supervised', 'standard', 'autonomous'];
  name = '';
  url = '';
  autonomy: Autonomy = 'supervised';

  ngOnInit(): void {
    this.reload();
  }

  register(): void {
    this.api.createRepository({ name: this.name.trim(), url: this.url.trim(), autonomy_level: this.autonomy }).subscribe({
      next: () => {
        this.adding.set(false);
        this.name = this.url = '';
        this.error.set('');
        this.reload();
      },
      error: (e: unknown) => this.error.set(apiError(e)),
    });
  }

  private reload(): void {
    this.api.repositories().subscribe({ next: (r) => this.repositories.set(r), error: () => undefined });
  }
}
