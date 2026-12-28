import { defineConfig } from "@playwright/test";

/** The production build on the real API: no mocks, no development server. Whatever already runs on the two ports is used. */
export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  workers: 4,
  forbidOnly: Boolean(process.env.CI),
  reporter: "list",
  timeout: 30_000,
  use: { baseURL: "http://localhost:3000", viewport: { width: 1440, height: 900 }, trace: "retain-on-failure" },
  webServer: [
    {
      command: `${process.env.PYTHON ?? "python"} -m uvicorn metricpilot.api.app:create_app --factory --port 8000 --log-level warning`,
      cwd: "..",
      env: { DATABASE_URL: "sqlite+aiosqlite:///./data/e2e.db" },
      url: "http://localhost:8000/healthz",
      reuseExistingServer: true,
    },
    { command: "npm start", url: "http://localhost:3000/icon.svg", reuseExistingServer: true },
  ],
});
