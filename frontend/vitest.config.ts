import { defineConfig } from 'vitest/config'

// Separate from vite.config.ts so that the production build does not load the test runner.
export default defineConfig({
  test: { environment: 'happy-dom', include: ['src/**/*.test.{ts,tsx}'], unstubGlobals: true, restoreMocks: true },
})
