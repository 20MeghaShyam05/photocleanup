import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig } from "@playwright/test";

const port = 8791;
process.env.E2E_INFO ??= join(tmpdir(), "photoclean-e2e.txt");

export default defineConfig({
  testDir: "./e2e",
  timeout: 120_000,
  workers: 1,
  fullyParallel: false,
  reporter: "list",
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    viewport: { width: 1280, height: 720 },
    trace: "retain-on-failure",
  },
  webServer: {
    command: `${process.env.PYTHON ?? "python"} ${process.env.E2E_SERVER ?? "e2e/server.py"}`,
    url: `http://127.0.0.1:${port}/?token=e2e-token`,
    env: { E2E_PORT: String(port) },
    timeout: 90_000,
    reuseExistingServer: false,
  },
});
