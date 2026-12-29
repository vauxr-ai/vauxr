import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import PluginsPanel, { type PluginEntry } from "./PluginsPanel";

function jsonResp(value: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => value,
  } as Response;
}

const samplePlugins: PluginEntry[] = [
  {
    id: "support",
    name: "Vauxr Support",
    distribution: "builtin",
  },
  {
    id: "langchain",
    name: "LangChain",
    distribution: "bundled",
  },
  {
    id: "demo-stt",
    name: "Demo Speech",
    version: "1.2.0",
    description: "Speech-to-text and TTS plugin",
    capabilities: ["stt", "tts", "realtime"],
    multi_instance: true,
    enabled: true,
    status: "enabled",
    source: "bundled",
    managed: true,
    settings_schema: [
      {
        key: "endpoint",
        label: "Endpoint URL",
        type: "string",
        required: true,
        choices: [],
      },
      {
        key: "threads",
        label: "Worker threads",
        type: "integer",
        required: false,
        choices: [],
        min: 1,
        max: 16,
      },
      {
        key: "vad",
        label: "Enable VAD",
        type: "boolean",
        required: false,
        choices: [],
      },
      {
        key: "language",
        label: "Language",
        type: "string",
        required: false,
        choices: ["auto", "en", "es"],
      },
      {
        key: "api_key",
        label: "API Key",
        type: "secret",
        required: false,
        choices: [],
      },
    ],
    settings: {
      values: {
        endpoint: "http://localhost:10300",
        threads: 2,
        vad: true,
        language: "auto",
      },
      secrets: { api_key: true },
    },
    options: {
      model_profiles: [],
      model_profiles_supported: false,
      agent_targets: [],
    },
  },
  {
    id: "demo-router",
    name: "Demo Router",
    version: "2.0.0",
    capabilities: ["agent", "connector"],
    multi_instance: false,
    enabled: false,
    status: "disabled",
    source: "third_party",
    managed: true,
    settings_schema: [
      {
        key: "model_profile",
        label: "Model profile",
        type: "model_profile",
        required: false,
        choices: [],
      },
      {
        key: "delegate_target",
        label: "Delegate target",
        type: "agent_target",
        required: false,
        choices: [],
      },
    ],
    settings: {
      values: { model_profile: "", delegate_target: "" },
      secrets: {},
    },
    options: {
      model_profiles: [
        {
          id: "openai-main",
          name: "OpenAI Primary",
          provider: "openai",
          model: "gpt-4o-mini",
        },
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

beforeEach(() => vi.restoreAllMocks());

it("renders discovered plugins, all 5 capability badges, error state, and integration catalog", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => jsonResp(samplePlugins)),
  );
  render(<PluginsPanel />);

  const speechCard = await screen.findByRole("article", {
    name: "Demo Speech runtime plugin",
  });
  const caps = within(speechCard).getByRole("list", {
    name: "Demo Speech capabilities",
  });
  expect(within(caps).getByText("STT")).toBeInTheDocument();
  expect(within(caps).getByText("TTS")).toBeInTheDocument();
  expect(within(caps).getByText("Realtime")).toBeInTheDocument();
  expect(within(speechCard).getByText("Multi-instance")).toBeInTheDocument();

  const routerCard = screen.getByRole("article", {
    name: "Demo Router runtime plugin",
  });
  const routerCaps = within(routerCard).getByRole("list", {
    name: "Demo Router capabilities",
  });
  expect(within(routerCaps).getByText("Agent")).toBeInTheDocument();
  expect(within(routerCaps).getByText("Connector")).toBeInTheDocument();

  const brokenCard = screen.getByRole("article", {
    name: "broken-plugin runtime plugin",
  });
  expect(within(brokenCard).getByRole("alert")).toHaveTextContent(
    "ImportError: missing dependency",
  );
  expect(
    within(brokenCard).getByRole("switch", { name: "Enable broken-plugin" }),
  ).toBeDisabled();

  const catalog = screen.getByRole("region", { name: "Integration plugins" });
  expect(within(catalog).getByText("Vauxr Support")).toBeInTheDocument();
  expect(within(catalog).getByText("LangChain")).toBeInTheDocument();
});

it("toggles plugin enable state and surfaces 409 active-usage conflict warnings", async () => {
  const user = userEvent.setup();
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => {
    if (path === "/api/plugins" && (!init?.method || init.method === "GET")) {
      return jsonResp(samplePlugins);
    }
    if (path === "/api/plugins/demo-router" && init?.method === "PATCH") {
      return jsonResp({
        ...samplePlugins[3],
        enabled: true,
        status: "enabled",
      });
    }
    if (path === "/api/plugins/demo-stt" && init?.method === "PATCH") {
      return jsonResp(
        {
          error: "Cannot disable plugin 'demo-stt' while referenced by active configuration",
          conflicts: [
            { kind: "speech_default", slot: "stt_backend", target: "demo-stt" },
          ],
        },
        409,
      );
    }
    return jsonResp({}, 404);
  });
  vi.stubGlobal("fetch", fetcher);

  render(<PluginsPanel />);
  const routerToggle = await screen.findByRole("switch", {
    name: "Enable Demo Router",
  });
  expect(routerToggle).not.toBeChecked();
  await user.click(routerToggle);
  await waitFor(() => expect(routerToggle).toBeChecked());

  const sttToggle = screen.getByRole("switch", { name: "Enable Demo Speech" });
  expect(sttToggle).toBeChecked();
  await user.click(sttToggle);

  const speechCard = screen.getByRole("article", {
    name: "Demo Speech runtime plugin",
  });
  const alert = await within(speechCard).findByRole("alert");
  expect(alert).toHaveTextContent("Plugin is currently in use");
  expect(alert).toHaveTextContent("Global speech default: stt_backend");
  expect(sttToggle).toBeChecked();
});

it("renders schema-driven settings for all field types, submits masked secrets, and persists values", async () => {
  const user = userEvent.setup();
  const putBodies: Array<{ path: string; body: unknown }> = [];
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => {
    if (path === "/api/plugins" && (!init?.method || init.method === "GET")) {
      return jsonResp(samplePlugins);
    }
    if (path === "/api/plugins/demo-stt/settings" && init?.method === "PUT") {
      const parsed = JSON.parse(String(init.body));
      putBodies.push({ path, body: parsed });
      return jsonResp({
        id: "demo-stt",
        name: "Demo Speech",
        values: parsed.values,
        secrets: { api_key: true },
      });
    }
    if (path === "/api/plugins/demo-router/settings" && init?.method === "PUT") {
      const parsed = JSON.parse(String(init.body));
      putBodies.push({ path, body: parsed });
      return jsonResp({
        id: "demo-router",
        name: "Demo Router",
        values: parsed.values,
        secrets: {},
        options: samplePlugins[3].options,
      });
    }
    return jsonResp({}, 404);
  });
  vi.stubGlobal("fetch", fetcher);

  render(<PluginsPanel />);
  const speechCard = await screen.findByRole("article", {
    name: "Demo Speech runtime plugin",
  });

  // Secret input starts empty with masked status message.
  const secretInput = within(speechCard).getByLabelText("API Key");
  expect(secretInput).toHaveValue("");
  expect(
    within(speechCard).getByText("Credential configured. Leave blank to retain."),
  ).toBeInTheDocument();

  await user.clear(within(speechCard).getByLabelText("Worker threads"));
  await user.type(within(speechCard).getByLabelText("Worker threads"), "6");
  await user.selectOptions(within(speechCard).getByLabelText("Language"), "en");
  await user.type(secretInput, "new-secret-value");
  await user.click(
    within(speechCard).getByRole("button", { name: "Save settings" }),
  );

  await within(speechCard).findByText("Settings saved.");
  expect(putBodies[0]).toEqual({
    path: "/api/plugins/demo-stt/settings",
    body: {
      values: {
        endpoint: "http://localhost:10300",
        threads: 6,
        vad: true,
        language: "en",
      },
      secrets: { api_key: "new-secret-value" },
      clear_secrets: [],
    },
  });
  expect(within(speechCard).getByLabelText("API Key")).toHaveValue("");

  // Router plugin renders model_profile and agent_target dropdowns dynamically.
  const routerCard = screen.getByRole("article", {
    name: "Demo Router runtime plugin",
  });
  await user.selectOptions(
    within(routerCard).getByLabelText("Model profile"),
    "openai-main",
  );
  await user.selectOptions(
    within(routerCard).getByLabelText("Delegate target"),
    "paired-claw",
  );
  await user.click(
    within(routerCard).getByRole("button", { name: "Save settings" }),
  );
  await within(routerCard).findByText("Settings saved.");
  expect(putBodies[1]).toEqual({
    path: "/api/plugins/demo-router/settings",
    body: {
      values: {
        model_profile: "openai-main",
        delegate_target: "paired-claw",
      },
      secrets: {},
      clear_secrets: [],
    },
  });
});

test("renders plain-English capability permission controls and saves grants via PUT /capabilities", async () => {
  const user = userEvent.setup();
  const capabilityPuts: { path: string; body: unknown }[] = [];
  const supportPlugin: PluginEntry = {
    id: "vauxr-support",
    name: "Vauxr Support",
    version: "1.0.0",
    capabilities: ["agent"],
    multi_instance: false,
    enabled: true,
    status: "enabled",
    source: "bundled",
    managed: true,
    requested_capabilities: [
      {
        id: "client.actions",
        reason: "Open requested views in your connected Vauxr web portal.",
        scope_kind: "client_action_allowlist",
      },
      {
        id: "webhooks.invoke",
        reason: "Trigger owner-approved named webhooks when you explicitly ask.",
        scope_kind: "webhook_allowlist",
      },
    ],
    capability_grants: {
      "client.actions": ["ui.navigate"],
      "webhooks.invoke": [],
    },
    options: {
      model_profiles: [],
      agent_targets: [],
      client_actions: [
        { name: "ui.navigate", description: "Open a view in the Vauxr web portal." },
      ],
      webhooks: [
        { id: "wh_1", name: "Living Room Lights" },
        { id: "wh_2", name: "Garage Door" },
      ],
    },
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      const method = init?.method ?? "GET";
      if (path === "/api/plugins" && method === "GET") {
        return jsonResp([supportPlugin]);
      }
      if (path === "/api/plugins/vauxr-support/capabilities" && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          grants: Record<string, string[]>;
        };
        capabilityPuts.push({ path, body });
        return jsonResp({
          plugin_id: "vauxr-support",
          capability_grants: body.grants,
          options: supportPlugin.options,
        });
      }
      throw new Error(`Unexpected request: ${method} ${path}`);
    }),
  );

  render(<PluginsPanel />);
  const card = await screen.findByRole("article", {
    name: "Vauxr Support runtime plugin",
  });
  const permsForm = within(card).getByRole("form", {
    name: "Vauxr Support permissions",
  });
  expect(
    within(permsForm).getByText(
      "Open requested views in your connected Vauxr web portal.",
    ),
  ).toBeInTheDocument();
  expect(
    within(permsForm).getByRole("checkbox", { name: /ui.navigate/ }),
  ).toBeChecked();
  const lightsCheckbox = within(permsForm).getByRole("checkbox", {
    name: "Living Room Lights",
  });
  expect(lightsCheckbox).not.toBeChecked();

  await user.click(lightsCheckbox);
  await user.click(
    within(permsForm).getByRole("button", { name: "Save permissions" }),
  );
  await within(card).findByText("Permissions saved.");
  expect(capabilityPuts).toEqual([
    {
      path: "/api/plugins/vauxr-support/capabilities",
      body: {
        grants: {
          "client.actions": ["ui.navigate"],
          "webhooks.invoke": ["wh_1"],
        },
      },
    },
  ]);
});

test("renders credential source selector, effective status pill, and Test connection inline result", async () => {
  const user = userEvent.setup();
  const putBodies: unknown[] = [];
  const openaiPlugin: PluginEntry = {
    id: "openai",
    name: "OpenAI Speech & Realtime",
    version: "1.0.0",
    capabilities: ["stt", "tts", "realtime"],
    multi_instance: true,
    enabled: true,
    status: "enabled",
    source: "bundled",
    managed: true,
    settings_schema: [
      {
        key: "api_key",
        label: "OpenAI API Key",
        type: "secret",
        required: false,
        choices: [],
        env_var: "OPENAI_API_KEY",
      },
    ],
    settings: {
      values: {},
      secrets: { api_key: false },
      credential_status: {
        api_key: {
          env_var: "OPENAI_API_KEY",
          env_configured: true,
          saved_configured: false,
          source: "environment",
          effective: "environment",
        },
      },
    },
    options: {
      model_profiles: [],
      model_profiles_supported: false,
      agent_targets: [],
    },
  };

  let testCalls = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      const method = init?.method ?? "GET";
      if (path === "/api/plugins" && method === "GET") {
        return jsonResp([openaiPlugin, samplePlugins[3]]);
      }
      if (path === "/api/plugins/openai/test" && method === "POST") {
        testCalls += 1;
        return jsonResp({
          state: "ready",
          detail: "endpoint=https://api.openai.com",
        });
      }
      if (path === "/api/plugins/openai/settings" && method === "PUT") {
        const parsed = JSON.parse(String(init?.body ?? "{}"));
        putBodies.push(parsed);
        return jsonResp({
          id: "openai",
          name: "OpenAI Speech & Realtime",
          values: {},
          secrets: { api_key: true },
          credential_status: {
            api_key: {
              env_var: "OPENAI_API_KEY",
              env_configured: true,
              saved_configured: true,
              source: "saved",
              effective: "saved",
            },
          },
        });
      }
      throw new Error(`Unexpected request: ${method} ${path}`);
    }),
  );

  render(<PluginsPanel />);
  const card = await screen.findByRole("article", {
    name: "OpenAI Speech & Realtime runtime plugin",
  });

  // Disabled plugin does not render a Test connection button.
  const disabledCard = screen.getByRole("article", {
    name: "Demo Router runtime plugin",
  });
  expect(
    within(disabledCard).queryByRole("button", { name: "Test connection" }),
  ).not.toBeInTheDocument();

  // Effective status pill shows active server env source, and password input is hidden.
  expect(
    within(card).getByText("Active: Server env OPENAI_API_KEY"),
  ).toBeInTheDocument();
  expect(
    within(card).queryByLabelText("OpenAI API Key"),
  ).not.toBeInTheDocument();

  // Test connection button calls POST /api/plugins/openai/test and shows inline result.
  await user.click(
    within(card).getByRole("button", { name: "Test connection" }),
  );
  const statusEl = await within(card).findByRole("status");
  expect(statusEl).toHaveTextContent("Ready");
  expect(statusEl).toHaveTextContent("endpoint=https://api.openai.com");
  expect(testCalls).toBe(1);

  // Switch source to Saved server credential -> reveals password input and submits secret_sources.
  const sourceSelect = within(card).getByLabelText("OpenAI API Key source");
  await user.selectOptions(sourceSelect, "saved");
  const keyInput = within(card).getByLabelText("OpenAI API Key");
  await user.type(keyInput, "sk-test-saved-key");
  await user.click(within(card).getByRole("button", { name: "Save settings" }));

  await within(card).findByText("Settings saved.");
  expect(
    within(card).getByText("Active: Saved server credential"),
  ).toBeInTheDocument();
  expect(putBodies).toEqual([
    {
      values: {},
      secrets: { api_key: "sk-test-saved-key" },
      clear_secrets: [],
      secret_sources: { api_key: "saved" },
    },
  ]);
});

it("hides Test connection for any plugin without plugin-level settings_schema", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      if (path === "/api/plugins") {
        return jsonResp([
          {
            id: "delegator",
            name: "Fast Delegator",
            source: "bundled",
            managed: true,
            version: "1.0.0",
            description: "Per-instance agent plugin.",
            capabilities: ["agent"],
            multi_instance: true,
            enabled: true,
            status: "enabled",
            settings_schema: [],
          },
          {
            id: "openclaw",
            name: "OpenClaw Connector",
            source: "bundled",
            managed: true,
            version: "1.0.0",
            description: "Connector plugin without plugin-level settings.",
            capabilities: ["connector"],
            multi_instance: false,
            enabled: true,
            status: "enabled",
            settings_schema: [],
          },
          samplePlugins[2],
        ]);
      }
      return jsonResp({}, 404);
    }),
  );

  render(<PluginsPanel />);
  const perInstanceCard = await screen.findByRole("article", {
    name: "Fast Delegator runtime plugin",
  });
  expect(
    within(perInstanceCard).queryByRole("button", { name: "Test connection" }),
  ).not.toBeInTheDocument();

  const connectorCard = screen.getByRole("article", {
    name: "OpenClaw Connector runtime plugin",
  });
  expect(
    within(connectorCard).queryByRole("button", { name: "Test connection" }),
  ).not.toBeInTheDocument();

  const speechCard = screen.getByRole("article", {
    name: "Demo Speech runtime plugin",
  });
  expect(
    within(speechCard).getByRole("button", { name: "Test connection" }),
  ).toBeInTheDocument();
});

it("offers direct navigation to Apps & Integrations from connector plugins", async () => {
  const user = userEvent.setup();
  const onNavigate = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      if (path === "/api/plugins") {
        return jsonResp([samplePlugins[3]]);
      }
      return jsonResp({}, 404);
    }),
  );

  render(<PluginsPanel onNavigate={onNavigate} />);
  const connectorCard = await screen.findByRole("article", {
    name: "Demo Router runtime plugin",
  });
  await user.click(
    within(connectorCard).getByRole("button", {
      name: "Pair in Apps & Integrations",
    }),
  );
  expect(onNavigate).toHaveBeenCalledWith("apps");
});
