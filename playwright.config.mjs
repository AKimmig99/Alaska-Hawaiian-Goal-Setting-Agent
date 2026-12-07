import { defineConfig, devices } from '@playwright/test'

// The CSP sweep (npm run test:csp). Point it at another server, e.g. the container, with CSP_BASE_URL.
const port = process.env.CSP_PORT ?? '8765'
const baseURL = process.env.CSP_BASE_URL ?? `http://127.0.0.1:${port}`

export default defineConfig({
  testDir: 'e2e',
  testMatch: '*.spec.mjs',
  workers: 1,
  reporter: 'list',
  use: { baseURL },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
    // Test-only: host.docker.internal (test:csp:firefox:docker) is plain http and not a secure context; treat it as one only then. The app no longer needs a secure context (src/lib/uuid.ts).
    {
      name: 'firefox',
      use: {
        ...devices['Desktop Firefox'],
        launchOptions: { firefoxUserPrefs: new URL(baseURL).hostname === 'host.docker.internal' ? { 'dom.securecontext.allowlist': 'host.docker.internal' } : {} },
      },
    },
    { name: 'webkit', use: { ...devices['Desktop Safari'] } },
  ],
  webServer: process.env.CSP_BASE_URL
    ? undefined
    : { command: 'bash e2e/serve.sh', url: `${baseURL}/readyz`, reuseExistingServer: false, timeout: 60_000 },
})
