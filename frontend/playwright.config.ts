import { defineConfig } from "@playwright/test";

const API_PORT = 8010;
const WEB_PORT = 3100;
const E2E_API_KEY = "e2e-local-proxy-secret";
const PYTHON_CMD =
  process.platform === "win32"
    ? "..\\backend\\.venv\\Scripts\\python.exe"
    : "../backend/.venv/bin/python";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: {
    timeout: 10_000,
  },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  use: {
    baseURL: `http://127.0.0.1:${WEB_PORT}`,
    trace: "retain-on-failure",
    launchOptions: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
      ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH }
      : undefined,
  },
  webServer: [
    {
      command: `${PYTHON_CMD} e2e/backend_server.py`,
      url: `http://127.0.0.1:${API_PORT}/health`,
      timeout: 30_000,
      reuseExistingServer: false,
      env: {
        RECALL_API_KEY: E2E_API_KEY,
        PROPOSAL_SIGNING_SECRET: "e2e-local-signing-secret",
        E2E_BACKEND_PORT: String(API_PORT),
      },
    },
    {
      command: `npx next start -H 127.0.0.1 -p ${WEB_PORT}`,
      url: `http://127.0.0.1:${WEB_PORT}/app`,
      timeout: 30_000,
      reuseExistingServer: false,
      env: {
        RECALL_API_URL: `http://127.0.0.1:${API_PORT}`,
        RECALL_API_KEY: E2E_API_KEY,
      },
    },
  ],
});
