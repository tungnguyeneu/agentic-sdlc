import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { of } from 'rxjs';

import { ApiService } from '../api/api.service';
import { Shell } from './shell';

@Component({ template: '' })
class Empty {}

async function render(url = '/'): Promise<HTMLElement> {
  TestBed.configureTestingModule({
    imports: [Shell],
    providers: [
      provideRouter([
        { path: '', component: Empty },
        { path: 'runs', component: Empty },
      ]),
      { provide: ApiService, useValue: { approvals: () => of([{}, {}]) } },
    ],
  });
  const fixture = TestBed.createComponent(Shell);
  await TestBed.inject(Router).navigateByUrl(url);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return fixture.nativeElement as HTMLElement;
}

function link(el: HTMLElement, name: string): HTMLAnchorElement | undefined {
  return [...el.querySelectorAll<HTMLAnchorElement>('header a')].find((a) => a.textContent?.trim().startsWith(name));
}

describe('Shell', () => {
  it('shows the top bar menu and the pending approvals count', async () => {
    const el = await render();
    expect(link(el, 'Overview')?.getAttribute('href')).toBe('/');
    expect(link(el, 'Runs')?.getAttribute('href')).toBe('/runs');
    expect(link(el, 'Approvals')?.getAttribute('href')).toBe('/approvals');
    expect(link(el, 'Repositories')?.getAttribute('href')).toBe('/repositories');
    expect(link(el, 'New run')?.getAttribute('href')).toBe('/runs/new');
    expect(el.querySelector('nav[aria-label="Main"]')).not.toBeNull();
    expect(el.querySelector('p-badge')?.textContent).toContain('2');
  });

  it('marks the current page in the menu', async () => {
    const el = await render('/runs');
    expect(link(el, 'Runs')?.getAttribute('aria-current')).toBe('page');
    expect(link(el, 'Overview')?.getAttribute('aria-current')).toBeNull();
  });
});
