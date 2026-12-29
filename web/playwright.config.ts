import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig } from "@playwright/test";

/**
 * E2E (docs/49 §11). Servers:
 *  - API: `poly serve` on 8901 with FakeModel + a fixed admin password and a
 *    gitignored DB under data/ (persists across runs, tests stay independent
 *    by creating fresh threads each time)
 *  - web: `vite preview` of the committed dist with its /api proxy aimed at
 *    8901 (POLY_API_TARGET); run `pnpm build` first (check.py enforces it)
 *  - dev: `/__kit` is dev-only (O-26); skip via PW_SKIP_KIT_DEV=1 when
 *    running preview-only specs on hosts where esbuild's optimizer is blocked.
 *
 * Browsers: default channel "msedge" (no download on Windows dev boxes);
 * CI sets PW_CHANNEL=chrome (GH runners ship Chrome, not Edge).
 */
const API_PORT = Number(process.env.PW_API_PORT ?? 8901);

interface ServerConfig {
  command: string;
  url: string;
  cwd?: string;
  reuseExistingServer?: boolean;
  timeout?: number;
  env?: Record<string, string>;
}

const SERVER_BLOCKS: ServerConfig[] = [
  {
    // --no-sync: a locally running `poly serve` locks the venv scripts and
    // uv's re-install step would fail before the server even starts
    command:
      `uv run --no-sync python -m polyopus serve --port ${API_PORT} --host 127.0.0.1`,
    url: `http://127.0.0.1:${API_PORT}/healthz`,
    cwd: "..",
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
    env: {
      // O-11 made the default environment production; Playwright runs the
      // embedded FakeModel server, so pin test mode + a strong local key.
      POLY_ENV: "test",
      POLY_SECRET_KEY: "e2e-only-secret-key-32-bytes-minimum",
      POLY_CONFIG_FILE: join(tmpdir(), "polyopus-e2e-config.json"),
      POLY_DB_PATH: "data/e2e-chat.db",
      POLY_WORKSPACE_DIR: "data/e2e-chat-ws",
      POLY_ADMIN_PASSWORD: "chat-e2e",
      POLY_E2E_RESET: "1",
      // The suite issues many parallel page-load/navigation requests from a
      // single admin identity; keep the global API limiter out of e2e so it
      // does not turn fast local runs into false 429s.
      POLY_API_RATE_LIMIT_PER_MINUTE: "0",
      POLY_MODEL_BASE_URL: "",
      POLY_MODEL_API_KEY: "",
      POLY_MODEL_NAME: "",
      POLY_ALLOW_FAKE_MODEL: "1",
      POLY_SKILL_MARKET_MODE: "hub",
      POLY_SKILL_MARKET_ORIGIN: "http://127.0.0.1:8902",
      POLY_SKILL_HUB_TIMEOUT_SECONDS: "5",
      POLY_EXPERT_MARKET_ORIGIN: "http://127.0.0.1:8902",
      POLY_EXPERT_MARKET_TIMEOUT_SECONDS: "5",
    },
  },
  {
    command: "uv run --no-sync python web/e2e/mock_market.py",
    url: "http://127.0.0.1:8902/api/v1/showcase/recommended",
    cwd: "..",
    reuseExistingServer: !process.env.CI,
    timeout: 30_000,
  },
  {
    command: "pnpm preview --port 4177 --strictPort",
    url: "http://127.0.0.1:4177/login",
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
    env: { POLY_API_TARGET: `http://127.0.0.1:${API_PORT}` },
  },
  {
    // O-26: /__kit is dev-only, so its Playwright checks target Vite dev.
    command: "pnpm dev --port 4178 --strictPort",
    url: "http://127.0.0.1:4178/__kit",
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
    env: {
      POLY_API_TARGET: `http://127.0.0.1:${API_PORT}`,
      // esbuild's optimizer child can be blocked from writing inside the
      // workspace by AV/sandbox; keep the dev cache in the OS temp dir.
      POLY_VITE_CACHE:
        process.env.POLY_VITE_CACHE || join(tmpdir(), "polyopus-vite-e2e"),
    },
  },
];

const webServer = process.env.PW_SKIP_KIT_DEV === "1"
  ? SERVER_BLOCKS.filter((server) => !String(server.command).includes("pnpm dev"))
  : SERVER_BLOCKS;

export default defineConfig({
  testDir: "./e2e",
  outputDir: ".playwright-output",
  timeout: 45_000,
  // specs share ONE backend + sqlite file; parallel workers make each
  // other's queue/idle assertions racy by construction -> run serially
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  use: {
    baseURL: process.env.PW_BASE_URL ?? "http://127.0.0.1:4177",
    channel: process.env.PW_CHANNEL || "msedge",
    screenshot: "only-on-failure",
  },
  webServer,
});
