import { definePreset } from '@primeuix/themes';
import Aura from '@primeuix/themes/aura';

/** Aura with the redesign's blue as the primary colour (docs/superpowers/specs/2026-12-01-web-ui-redesign-design.md). */
export const SdlcPreset = definePreset(Aura, {
  semantic: {
    primary: {
      50: '#eef2fe',
      100: '#dce5fd',
      200: '#bccbfb',
      300: '#93a9f7',
      400: '#6280f1',
      500: '#2f5bea',
      600: '#2549cf',
      700: '#1e3fa8',
      800: '#1d3787',
      900: '#1c316b',
      950: '#141f43',
    },
  },
});
