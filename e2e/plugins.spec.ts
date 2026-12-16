import { createHash } from "node:crypto";
import { test, expect, login } from "./auth-fixture";

for (const width of [390, 1366]) {
  test(`implemented plugin package download at ${width}`, async ({ page, server }) => {
    await page.setViewportSize({ width, height: 900 });
    await login(page, server);
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await page
      .getByRole("navigation", { name: "Settings sections" })
      .getByRole("button", { name: /^Plugins/ })
      .click();
    const plugins = page.getByRole("region", { name: "Integration plugins", exact: true });
    await expect(
      plugins.getByRole("link", { name: "Download OpenClaw plugin", exact: true }),
    ).toBeVisible();
    const response = await page.request.get(server.origin + "/api/plugins");
    expect(response.status()).toBe(200);
    const entry = (await response.json()).find((p: any) => p.id === "openclaw");
    const archive = await page.request.get(server.origin + entry.download);
    expect(archive.status()).toBe(200);
    expect(createHash("sha256").update(await archive.body()).digest("hex")).toBe(entry.sha256);
    await expect(plugins).toContainText("Pipecat integration plugin is not available");
    await plugins.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `/tmp/vauxr-plugins-${width}.png`, fullPage: true });
  });
}

test("runtime plugin discovery, live toggle, active-usage guard, secret masking, and schema-driven settings persistence", async ({
  page,
  server,
}) => {
  await page.setViewportSize({ width: 1366, height: 900 });
  await login(page, server);

  // Stateful mock over /api/plugins* to exercise discovered PluginHost plugins in the real browser UI.
  let state: Record<string, any>[] = [
    {
      id: "demo-speech",
      name: "Demo Speech",
      version: "1.4.0",
      description: "Multi-capability speech plugin",
      capabilities: ["stt", "tts", "realtime"],
      multi_instance: true,
      enabled: true,
      status: "enabled",
      source: "bundled",
      managed: true,
      settings_schema: [
        { key: "endpoint", label: "Endpoint URL", type: "string", required: true, choices: [] },
        { key: "threads", label: "Worker threads", type: "integer", required: false, choices: [], min: 1, max: 16 },
        { key: "vad", label: "Enable VAD", type: "boolean", required: false, choices: [] },
        { key: "language", label: "Language", type: "string", required: false, choices: ["auto", "en", "es"] },
        { key: "api_key", label: "API Key", type: "secret", required: false, choices: [] },
      ],
      settings: {
        values: { endpoint: "http://localhost:10300", threads: 2, vad: true, language: "auto" },
        secrets: { api_key: true },
      },
      options: { model_profiles: [], model_profiles_supported: false, agent_targets: [] },
    },
    {
      id: "demo-router",
      name: "Demo Router",
      version: "2.0.0",
      description: "Schema-driven router agent",
      capabilities: ["agent", "connector"],
      multi_instance: false,
      enabled: false,
      status: "disabled",
      source: "third_party",
      managed: true,
      settings_schema: [
        { key: "model_profile", label: "Model profile", type: "model_profile", required: false, choices: [] },
        { key: "delegate_target", label: "Delegate target", type: "agent_target", required: false, choices: [] },
      ],
      settings: {
        values: { model_profile: "", delegate_target: "" },
        secrets: {},
      },
      options: {
        model_profiles: [
          { id: "openai-main", name: "OpenAI Primary", provider: "openai", model: "gpt-4o-mini" },
        ],
        model_profiles_supported: true,
        agent_targets: [
          { id: "helper-agent", name: "Helper Agent", kind: "agent" },
          { id: "paired-claw", name: "Paired OpenClaw", kind: "connector" },
        ],
      },
    },
    {
      id: "broken-plugin",
      name: "broken-plugin",
      version: "",
      capabilities: [],
      multi_instance: false,
      enabled: false,
      status: "failed",
      error_code: "import_error",
      error: "ImportError: missing dependency",
      source: "third_party",
      managed: true,
      settings_schema: [],
      settings: { values: {}, secrets: {} },
    },
  ];
  let storedSecret = "initial-secret-never-shown";

  await page.route("**/api/plugins", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(state),
      });
      return;
    }
    await route.continue();
  });

  await page.route("**/api/plugins/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const id = decodeURIComponent(url.pathname.split("/").pop() ?? "");
    if (req.method() === "PATCH") {
      const body = JSON.parse(req.postData() ?? "{}");
      if (id === "demo-speech" && body.enabled === false) {
        await route.fulfill({
          status: 409,
          contentType: "application/json",
          body: JSON.stringify({
            error: "Cannot disable plugin 'demo-speech' while referenced by active configuration",
            conflicts: [{ kind: "speech_default", slot: "stt_backend", target: "demo-speech" }],
          }),
        });
        return;
      }
      state = state.map((item) =>
        item.id === id
          ? { ...item, enabled: Boolean(body.enabled), status: body.enabled ? "enabled" : "disabled" }
          : item,
      );
      const updated = state.find((item) => item.id === id);
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(updated),
      });
      return;
    }
    await route.continue();
  });

  await page.route("**/api/plugins/*/settings", async (route) => {
    const req = route.request();
    const parts = new URL(req.url()).pathname.split("/");
    const id = decodeURIComponent(parts[parts.length - 2] ?? "");
    if (req.method() === "PUT") {
      const body = JSON.parse(req.postData() ?? "{}");
      if (body.secrets?.api_key) {
        storedSecret = body.secrets.api_key;
      }
      if (Array.isArray(body.clear_secrets) && body.clear_secrets.includes("api_key")) {
        storedSecret = "";
      }
      state = state.map((item) =>
        item.id === id
          ? {
              ...item,
              settings: {
                values: { ...item.settings.values, ...body.values },
                secrets: id === "demo-speech" ? { api_key: Boolean(storedSecret) } : item.settings.secrets,
              },
            }
          : item,
      );
      const updated = state.find((item) => item.id === id)!;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: updated.id,
          name: updated.name,
          values: updated.settings.values,
          secrets: updated.settings.secrets,
          options: updated.options,
        }),
      });
      return;
    }
    await route.continue();
  });

  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page
    .getByRole("navigation", { name: "Settings sections" })
    .getByRole("button", { name: /^Plugins/ })
    .click();

  const speechCard = page.getByRole("article", { name: "Demo Speech runtime plugin" });
  await expect(speechCard).toBeVisible();
  const speechCaps = speechCard.getByRole("list", { name: "Demo Speech capabilities" });
  await expect(speechCaps.getByText("STT", { exact: true })).toBeVisible();
  await expect(speechCaps.getByText("TTS", { exact: true })).toBeVisible();
  await expect(speechCaps.getByText("Realtime", { exact: true })).toBeVisible();

  const routerCard = page.getByRole("article", { name: "Demo Router runtime plugin" });
  const routerCaps = routerCard.getByRole("list", { name: "Demo Router capabilities" });
  await expect(routerCaps.getByText("Agent", { exact: true })).toBeVisible();
  await expect(routerCaps.getByText("Connector", { exact: true })).toBeVisible();

  const brokenCard = page.getByRole("article", { name: "broken-plugin runtime plugin" });
  await expect(brokenCard.getByRole("alert")).toContainText("ImportError: missing dependency");
  await expect(brokenCard.getByRole("switch", { name: "Enable broken-plugin" })).toBeDisabled();

  // Enable third-party router plugin.
  const routerToggle = routerCard.getByRole("switch", { name: "Enable Demo Router" });
  await expect(routerToggle).not.toBeChecked();
  await routerToggle.click();
  await expect(routerToggle).toBeChecked();

  // Attempt to disable in-use speech plugin -> 409 active-usage guard warning.
  const speechToggle = speechCard.getByRole("switch", { name: "Enable Demo Speech" });
  await expect(speechToggle).toBeChecked();
  await speechToggle.click();
  await expect(speechCard.getByRole("alert")).toContainText("Plugin is currently in use");
  await expect(speechCard.getByRole("alert")).toContainText("Global speech default: stt_backend");
  await expect(speechToggle).toBeChecked();

  // Verify secret masking and schema-driven settings persistence.
  const secretInput = speechCard.getByLabel("API Key", { exact: true });
  await expect(secretInput).toHaveValue("");
  await expect(speechCard).not.toContainText("initial-secret-never-shown");
  await expect(speechCard).toContainText("Credential configured. Leave blank to retain.");

  await speechCard.getByLabel("Worker threads").fill("8");
  await speechCard.getByLabel("Language").selectOption("en");
  await secretInput.fill("rotated-secret-999");
  await speechCard.getByRole("button", { name: "Save settings" }).click();
  await expect(speechCard.getByText("Settings saved.")).toBeVisible();
  await expect(secretInput).toHaveValue("");
  await expect(speechCard).not.toContainText("rotated-secret-999");

  await routerCard.getByLabel("Model profile").selectOption("openai-main");
  await routerCard.getByLabel("Delegate target").selectOption("paired-claw");
  await routerCard.getByRole("button", { name: "Save settings" }).click();
  await expect(routerCard.getByText("Settings saved.")).toBeVisible();

  // Refresh plugins and verify persisted settings remain populated with secret masked.
  await page.getByRole("button", { name: "Refresh plugins" }).click();
  await expect(speechCard.getByLabel("Worker threads")).toHaveValue("8");
  await expect(speechCard.getByLabel("Language")).toHaveValue("en");
  await expect(speechCard.getByLabel("API Key", { exact: true })).toHaveValue("");
  await expect(routerCard.getByLabel("Model profile")).toHaveValue("openai-main");
  await expect(routerCard.getByLabel("Delegate target")).toHaveValue("paired-claw");
});
