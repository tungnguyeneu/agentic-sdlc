import { Component } from '@angular/core';

import { Shell } from './shell/shell';

@Component({
  selector: 'app-root',
  imports: [Shell],
  template: '<sdlc-shell />',
})
export class App {}
