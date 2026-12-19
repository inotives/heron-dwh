import { defineConfig, devices } from "@playwright/test";

/**
 * Browser tests for Phase 5a (IP-0006). They run against the disposable
 * heron-test Compose stack, started by
 * backend/tests/integration/test_phase5a_e2e.py, which passes the frontend URL
 * and per-run test accounts in E2E_* variables. Nothing here starts a server.
 */
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  outputDir: "test-results",
  use: {
    baseURL: process.env.E2E_BASE_URL,
    trace: "off",
    screenshot: "off",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
});
