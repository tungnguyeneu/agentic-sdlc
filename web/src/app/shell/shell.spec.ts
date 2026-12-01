import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { of } from 'rxjs';

import { ApiService } from '../api/api.service';
import { Shell } from './shell';

describe('Shell', () => {
  it('shows the menu and the pending approvals count', async () => {
    TestBed.configureTestingModule({
      imports: [Shell],
      providers: [provideRouter([]), { provide: ApiService, useValue: { approvals: () => of([{}, {}]) } }],
    });
    const fixture = TestBed.createComponent(Shell);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const text = (fixture.nativeElement as HTMLElement).textContent ?? '';
    expect(text).toContain('Runs');
    expect(text).toContain('Approvals');
    expect(text).toContain('Repositories');
    expect((fixture.nativeElement as HTMLElement).querySelector('p-badge')?.textContent).toContain('2');
  });
});
