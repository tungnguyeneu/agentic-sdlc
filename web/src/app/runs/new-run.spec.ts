import { Component } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { of } from 'rxjs';

import { ApiService } from '../api/api.service';
import { RepositoryOut, RunCreate } from '../api/models';
import { NewRun, REQUEST_TEMPLATE } from './new-run';

@Component({ template: '' })
class Blank {}

const repo = (extra: Partial<RepositoryOut>): RepositoryOut => ({
  id: 2,
  name: 'spring-sample',
  url: 'http://localhost:3000/sdlc/spring-sample.git',
  stack: 'java',
  build_tool: 'gradle',
  autonomy_level: 'standard',
  config: {},
  created_at: '2026-12-01T10:00:00Z',
  ...extra,
});

async function render(repos: RepositoryOut[], query: Record<string, string> = {}) {
  const created: RunCreate[] = [];
  TestBed.configureTestingModule({
    imports: [NewRun],
    providers: [
      provideRouter([{ path: 'runs/:id', component: Blank }]),
      { provide: ActivatedRoute, useValue: { snapshot: { queryParamMap: convertToParamMap(query) } } },
      {
        provide: ApiService,
        useValue: {
          repositories: () => of(repos),
          createRun: (body: RunCreate) => {
            created.push(body);
            return of({ id: 9 });
          },
        },
      },
    ],
  });
  const fixture = TestBed.createComponent(NewRun);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return { fixture, el: fixture.nativeElement as HTMLElement, created };
}

async function settle(fixture: ComponentFixture<NewRun>): Promise<void> {
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
}

function radio(el: HTMLElement, id: string): HTMLInputElement {
  return el.querySelector(`#${id}`) as HTMLInputElement;
}

async function type(fixture: ComponentFixture<NewRun>, text: string): Promise<HTMLTextAreaElement> {
  const area = (fixture.nativeElement as HTMLElement).querySelector('#request') as HTMLTextAreaElement;
  area.value = text;
  area.dispatchEvent(new Event('input'));
  await settle(fixture);
  return area;
}

function asks(el: HTMLElement): string[] {
  return [...el.querySelectorAll('.steps li')].filter((li) => li.textContent?.includes('asks you')).map((li) => li.getAttribute('data-stage') ?? '');
}

describe('NewRun', () => {
  it('preselects the repository from the query parameter', async () => {
    const { el } = await render([repo({ id: 1, name: 'smoke' }), repo({})], { repo: '2' });
    expect(radio(el, 'repo-2').checked).toBe(true);
    expect(radio(el, 'repo-1').checked).toBe(false);
  });

  it('preselects the only repository', async () => {
    const { el } = await render([repo({})]);
    expect(radio(el, 'repo-2').checked).toBe(true);
  });

  it('inserts the template only into an empty request', async () => {
    const { fixture, el } = await render([repo({})]);
    const insert = [...el.querySelectorAll('button')].find((b) => b.textContent?.includes('Insert template'))!;
    insert.click();
    await settle(fixture);
    expect((el.querySelector('#request') as HTMLTextAreaElement).value).toBe(REQUEST_TEMPLATE);
    await type(fixture, 'mine');
    insert.click();
    await settle(fixture);
    expect((el.querySelector('#request') as HTMLTextAreaElement).value).toBe('mine');
  });

  it('shows which stages will ask you', async () => {
    const standard = await render([repo({})]);
    expect(asks(standard.el)).toEqual(['plan', 'pr']);
    TestBed.resetTestingModule();
    const noPlan = await render([repo({ config: { optional_gates: { approve_plan: false } } })]);
    expect(asks(noPlan.el)).toEqual(['pr']);
  });

  it('sends the chosen launcher, or none for the server default', async () => {
    const { fixture, el, created } = await render([repo({})]);
    await type(fixture, 'x');
    radio(el, 'launcher-docker').click();
    await settle(fixture);
    (el.querySelector('button[type="submit"]') as HTMLButtonElement).click();
    await settle(fixture);
    expect(created[0]).toEqual({ repository_id: 2, base_branch: 'main', request_text: 'x', launcher: 'docker' });
    radio(el, 'launcher-default').click();
    await settle(fixture);
    fixture.componentInstance.submit();
    expect('launcher' in created[1]).toBe(false);
  });

  it('submits with Ctrl+Enter in the request', async () => {
    const { fixture, created } = await render([repo({})]);
    const area = await type(fixture, 'y');
    area.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true }));
    await settle(fixture);
    expect(created.length).toBe(1);
  });
});
