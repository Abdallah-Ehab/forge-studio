import { resolve } from 'node:path'
import { defineConfig } from '@playwright/test'

// Two runs can go side by side when each has its own ports and build folder.
const PORT = Number(process.env.FORGE_E2E_PORT ?? 5183)
const DIST = resolve(import.meta.dirname, process.env.FORGE_E2E_DIST ?? 'dist')
// Vite allows one build and one preview per project at a time. A run with its own build folder can't disturb another, so only that one may skip the check.
const BYPASS = process.env.FORGE_E2E_DIST ? ' --bypass-lock' : ''
const URL = `http://127.0.0.1:${PORT}`

export default defineConfig({
  testDir: 'tests/e2e',
  outputDir: `test-results/${PORT}`,
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL: URL,
    viewport: { width: 1600, height: 950 },
    launchOptions: {
      executablePath: process.env.CHROMIUM ?? '/usr/bin/chromium',
      // The machine's GPU when headless Chromium can get at one, otherwise software drawing, which is far slower.
      ignoreDefaultArgs: ['--disable-gpu'],
      args: ['--use-angle=gl-egl', '--ignore-gpu-blocklist', '--enable-unsafe-swiftshader'],
    },
  },
  webServer: {
    command: `pnpm exec vite build --outDir "${DIST}" --emptyOutDir${BYPASS} && pnpm exec vite preview --outDir "${DIST}" --host 127.0.0.1 --port ${PORT} --strictPort${BYPASS}`,
    url: URL,
    reuseExistingServer: false, // never test a stale build
    timeout: 120_000,
  },
})
