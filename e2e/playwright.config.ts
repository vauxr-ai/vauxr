import { domainTestMatch } from '../scripts/playwright-domains.mjs';
import { defineConfig, devices } from "@playwright/test";

// Owner setup renders one-time secrets; suppress automatic failure DOM snapshots too.
process.env.PLAYWRIGHT_NO_COPY_PROMPT = "1";

process.env.VAUXR_TELEMETRY_ENABLED = "false";

const baseURL = process.env.VAUXR_URL ?? "http://localhost:8080";

export default defineConfig({
  testDir: ".",
  testMatch: process.env.VAUXR_E2E_DOMAIN ? domainTestMatch(process.env.VAUXR_E2E_DOMAIN) : /.*\.spec\.ts$/,
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["list"]] : "list",
  use: {
    baseURL,
    trace: "off",
    screenshot: "off",
    video: "off",
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
  ],
});
