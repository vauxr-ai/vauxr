import { test as base, expect, type Page } from "@playwright/test";
import { spawn, execFileSync, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync, openSync, closeSync, writeFileSync, fsyncSync, renameSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve } from "node:path";
import { createInterface } from "node:readline";
import { randomBytes, generateKeyPairSync, sign } from "node:crypto";

const root = resolve(import.meta.dirname, "..");
export const id = () => randomBytes(16).toString("hex");
export interface Server {
  origin: string;
  data: string;
  claim: () => string;
  restart: () => Promise<void>;
}
async function stop(child: ChildProcess) {
  if (child.exitCode !== null || child.signalCode !== null) return;
  await new Promise<void>(resolve => {
    const timer = setTimeout(() => child.kill("SIGKILL"), 5000);
    child.once("exit", () => { clearTimeout(timer); resolve(); });
    child.kill("SIGTERM");
  });
}
export const test = base.extend<{ server: Server; mockTelemetry: boolean }>({
  mockTelemetry: [false, { option: true }],
  server: async ({ mockTelemetry }, use) => {
    const tempRoot = mkdtempSync(resolve(tmpdir(), "vauxr-auth53-"));
    const data = resolve(tempRoot, "data");
    // Allowlist environment: never inherit live routing, provider, TLS or auth settings.
    const env = { PATH: process.env.PATH, PYTHONPATH: resolve(root, "src"),
      VAUXR_CONFIG_DIR: resolve(tempRoot, "config"), VAUXR_DATA_DIR: data, VAUXR_TELEMETRY_ENABLED: "false", REALTIME_ENABLED: "0", STT_URL: "tcp://127.0.0.1:1", TTS_URL: "tcp://127.0.0.1:1" };
    let child: ChildProcess | undefined;
    const fixture: Server = { origin: "", data,
      claim: () => execFileSync("python3", ["-c",
        "import os; from pathlib import Path; from vauxr.auth.store import CredentialStore; from vauxr.auth.owner import OwnerAuth; print(OwnerAuth(CredentialStore(Path(os.environ['VAUXR_DATA_DIR'])/'authz.json')).console_claim())"],
        { cwd: root, env: { ...env, OWNER_HTTP_ORIGIN: fixture.origin }, encoding: "utf8" }).trim(),
      restart: async () => { if (child) await stop(child); await start(); },
    };
    async function start() {
      const args = ["e2e/disposable_server.py"];
      if (mockTelemetry) args.push("--mock-telemetry");
      child = spawn("python3", args, { cwd: root,
        env: { ...env, VAUXR_TEST_PORT: fixture.origin ? new URL(fixture.origin).port : "0" }, stdio: ["ignore", "pipe", "ignore"] });
      fixture.origin = await new Promise<string>((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error("Disposable server startup timed out")), 10000);
        const lines = createInterface({ input: child!.stdout! });
        child!.once("exit", () => { clearTimeout(timer); reject(new Error("Disposable server exited")); });
        lines.once("line", line => {
          clearTimeout(timer); lines.close();
          if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(line)) reject(new Error("Invalid fixture origin"));
          else resolve(line);
        });
      });
      expect((await fetch(fixture.origin + "/api/auth/status")).status).toBe(200);
    }
    try {
      await start();
      await use(fixture);
    } finally {
      if (child) await stop(child);
      rmSync(tempRoot, { recursive: true, force: true });
    }
  },
});
export { expect };

export async function login(page: Page, server: Server) {
  await page.goto(server.origin);
  await expect(page.getByRole("main")).toHaveCount(0);
  await page.getByLabel("Console claim code", { exact: true }).fill(server.claim());
  await page.getByRole("button", { name: "Claim server" }).click();
  await expect(page.locator("output")).toBeVisible();
  const token = (await page.locator("output").textContent())!;
  await page.getByRole("button", { name: "I saved this in my password manager" }).click();
  await expect(page.locator("output")).toHaveCount(0);
  await page.getByLabel("Operator token", { exact: true }).fill(token);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("main")).toBeVisible();
  return token;
}

export async function native(server: Server, path: string, body?: object, token?: string) {
  return fetch(server.origin + path, { method: body ? "POST" : "GET", redirect: "error",
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
}
export async function client(server: Server, action: string, body: object) {
  const response = await native(server, `/api/integrations/v1/${action}`, body);
  expect(response.status).toBe(200);
  return response.json();
}
export async function requestIntegration(server: Server, display_name = "Synthetic OpenClaw") {
  const secret = { request_id: id(), request_secret: randomBytes(32).toString("hex") };
  const request = await client(server, "request", { ...secret, origin: server.origin, display_name,
    expires_at: Math.floor(Date.now() / 1000) + 290 });
  return { secret, request };
}

// Synthetic native client storage, not the plugin SDK or firmware persistence implementation.
export function save(server: Server, credential: string, operation_id = "") {
  const path = resolve(server.data, "synthetic-client.json");
  const temporary = path + ".new";
  const fd = openSync(temporary, "w", 0o600);
  try { writeFileSync(fd, JSON.stringify({ credential, operation_id })); fsyncSync(fd); }
  finally { closeSync(fd); }
  renameSync(temporary, path);
  const dir = openSync(server.data, "r");
  try { fsyncSync(dir); } finally { closeSync(dir); }
  const saved = JSON.parse(readFileSync(path, "utf8"));
  expect(saved.credential === credential && saved.operation_id === operation_id).toBe(true);
  return saved.credential as string;
}

export async function socket(server: Server, path: string, frame: object) {
  const ws = new WebSocket(server.origin.replace("http:", "ws:") + path);
  const messages: Record<string, unknown>[] = [];
  ws.addEventListener("message", event => {
    if (typeof event.data === "string") messages.push(JSON.parse(event.data));
  });
  await new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => { ws.close(); reject(new Error("Socket startup timed out")); }, 5000);
    ws.addEventListener("open", () => { clearTimeout(timer); ws.send(JSON.stringify(frame)); resolve(); }, { once: true });
    ws.addEventListener("error", () => { clearTimeout(timer); reject(new Error("Socket startup failed")); }, { once: true });
  });
  await expect.poll(() => messages.length).toBeGreaterThan(0);
  return { ws, messages };
}

export async function pairDevice(server: Server, integration: string) {
  const keys = generateKeyPairSync("ed25519");
  const post = async (action: string, body: object, token?: string) => {
    const response = await native(server, `/api/enrollment/v1/${action}`, body, token);
    expect(response.status).toBe(200);
    return response.json();
  };
  const challenge = await post("request", { kind: "physical", display_name: "Synthetic speaker",
    public_key: keys.publicKey.export({ format: "der", type: "spki" }).subarray(-32).toString("hex") });
  const signature = (action: string) => sign(null, Buffer.from(JSON.stringify([
    "vauxr-enrollment", action, ...["version", "request_id", "server_id", "origin", "kind",
      "public_key", "device_id", "nonce", "expires_at", "owner_generation", "display_name"].map(k => challenge[k]),
  ])), keys.privateKey).toString("hex");
  const proof = await post("prove", { request_id: challenge.request_id, signature: signature("prove") });
  for (const action of ["initiate", "approve"]) {
    const approval = await post(action, { request_id: challenge.request_id, code: proof.code }, integration);
    expect(Object.keys(approval).sort()).toEqual(["device_id", "status"]);
  }
  return post("redeem", { request_id: challenge.request_id, signature: signature("redeem") });
}

// Synthetic media tests need a framework that implements Live; built-in Support is Pipeline-only.
export function seedRealtimeAgent(server: Server) {
  const path = resolve(server.data, "agents.json");
  const data = JSON.parse(readFileSync(path, "utf8"));
  const agentId = "f".repeat(32);
  data.agents = [...data.agents.filter((agent: any) => agent.id !== agentId), {
    id:agentId, name:"Synthetic realtime integration", type:"openclaw", createdAt:"2026-01-01T00:00:00Z",
  }];
  data.active_agent = agentId;
  writeFileSync(path, JSON.stringify(data));
}

/** Follow product navigation rather than assuming all Settings are mounted. */
export async function openSettings(page: Page, section: string) {
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("navigation", { name: "Settings sections" })
    .getByRole("button", { name: new RegExp("^" + section) }).click();
}
export async function openIntegrations(page: Page) {
  await openSettings(page, "Apps & Integrations");
}

/** Management dialogs intentionally make shell and voice controls inert. */
export async function closeAgentDetail(page: Page) {
  const detail = page.locator("dialog:is(.agent-detail-modal, .device-pipeline-modal)[open]");
  if (await detail.isVisible()) await detail.getByRole("button", {name:"Close dialog",exact:true}).click();
}

/** Use the explicit row menu; the row and name are deliberately not click targets. */
export async function openAgentAction(page: Page, label: string) {
  const menu = page.locator('details.agent-actions').filter({has:page.getByRole('button',{name:label,exact:true,includeHidden:true})});
  if (!await menu.getAttribute('open')) {
    if (!await menu.evaluate(el=>(el as HTMLDetailsElement).open)) await menu.locator('summary').click();
  }
  await page.getByRole('button',{name:label,exact:true}).click();
}

/** The browser-only route is selected from the agent row, never the device settings. */
export async function talkWithAgent(page: Page, agentId: string) {
  const collapse = page.getByRole("button", {name: "Collapse Voice Assistant"});
  const talk = page.locator(`[data-agent-id="${agentId}"]`).getByRole("button", { name: /^Talk with / });
  const name = (await talk.getAttribute("aria-label"))!.slice("Talk with ".length);
  const selected = page.waitForResponse(response => response.request().method() === "PATCH" && /\/api\/devices\/[^/]+\/speech$/.test(new URL(response.url()).pathname));
  await expect(async () => {
    if (await collapse.isVisible()) await collapse.click();
    await talk.click({ timeout: 2000 });
  }).toPass();
  expect((await selected).ok()).toBeTruthy();
  await expect(page.locator("#voice-assistant").getByRole("heading", {name, exact:true})).toBeVisible();
}
