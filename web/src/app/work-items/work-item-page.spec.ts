import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { of } from 'rxjs';

import { ApiService } from '../api/api.service';
import { JobOut, RepositoryOut, RunOut, RunStatus, WorkItemOut } from '../api/models';
import { WorkItemPage } from './work-item-page';

const job = (extra: Partial<JobOut>): JobOut => ({
  id: 1,
  kind: 'initial',
  request_text: 'Add greetings\nmore',
  entry_stage: 'plan',
  status: 'DONE',
  created_at: '2026-12-01T10:00:00Z',
  run_ids: [6],
  ...extra,
});

const ITEM: WorkItemOut = {
  id: 5,
  repository_id: 2,
  base_branch: 'main',
  branch: 'agent/wi-5',
  pr_url: 'http://localhost:3000/sdlc/spring-sample/pulls/31',
  jobs: [job({}), job({ id: 2, kind: 'follow_up', request_text: 'Explain the fallback', status: 'RUNNING', run_ids: [8] })],
};

const REPO = { id: 2, name: 'spring-sample' } as RepositoryOut;

async function render(latest: RunStatus): Promise<HTMLElement> {
  TestBed.configureTestingModule({
    imports: [WorkItemPage],
    providers: [
      provideRouter([]),
      {
        provide: ApiService,
        useValue: {
          workItem: () => of(ITEM),
          repository: () => of(REPO),
          run: (id: number) => of({ id, work_item_id: 5, status: latest, launcher: 'local' } as RunOut),
          messages: () => of([]),
        },
      },
    ],
  });
  const fixture = TestBed.createComponent(WorkItemPage);
  fixture.componentRef.setInput('id', '5');
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return fixture.nativeElement as HTMLElement;
}

describe('WorkItemPage', () => {
  it('shows the title, repository, branch and PR', async () => {
    const el = await render('RUNNING');
    expect(el.querySelector('h1')?.textContent).toContain('Add greetings');
    expect(el.querySelector('.meta')?.textContent).toContain('spring-sample');
    expect(el.querySelector('.meta')?.textContent).toContain('agent/wi-5');
    expect(el.querySelector('a.pr-link')?.getAttribute('href')).toBe('http://localhost:3000/sdlc/spring-sample/pulls/31');
  });

  it('lists the jobs with links to their runs, and the mailbox', async () => {
    const el = await render('RUNNING');
    const jobs = el.querySelectorAll('.job');
    expect(jobs.length).toBe(2);
    expect([...el.querySelectorAll('a.run-link')].map((a) => a.getAttribute('href'))).toEqual(['/runs/6', '/runs/8']);
    expect(el.querySelector('sdlc-mailbox-panel')).not.toBeNull();
  });

  it('offers a follow-up only when the latest run ended DONE or FAILED', async () => {
    expect((await render('RUNNING')).querySelector('sdlc-follow-up-form')).toBeNull();
    TestBed.resetTestingModule();
    expect((await render('DONE')).querySelector('sdlc-follow-up-form')).not.toBeNull();
  });
});
