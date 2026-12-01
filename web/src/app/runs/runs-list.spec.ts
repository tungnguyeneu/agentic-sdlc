import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { of } from 'rxjs';

import { ApiService } from '../api/api.service';
import { RunOut } from '../api/models';
import { RunsList } from './runs-list';

describe('RunsList', () => {
  it('shows each run under the page heading with its title line', async () => {
    const run = { id: 6, repository_name: 'spring-sample', status: 'DONE', current_stage: null, launcher: 'local',
      request_text: '\nAdd greetings\nsecond line', created_at: '2026-12-01T10:00:00Z' } as unknown as RunOut;
    TestBed.configureTestingModule({
      imports: [RunsList],
      providers: [provideRouter([]), { provide: ApiService, useValue: { runs: () => of([run]) } }],
    });
    const fixture = TestBed.createComponent(RunsList);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.page h1')?.textContent).toContain('Runs');
    const cell = el.querySelector('td.request') as HTMLElement;
    expect(cell.textContent?.trim()).toBe('Add greetings');
  });
});
