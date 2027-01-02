import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ModelProviders } from "./ProviderSettings";
import SettingsPanel from "./SettingsPanel";
const defaultSpecs = [
  {
    id: "openai",
    label: "OpenAI",
    protocol: "openai" as const,
    default_endpoint: "https://api.openai.com",
    allowed_auth: ["environment", "inline", "none"] as const,
    env_var: "OPENAI_API_KEY",
    env_configured: false,
    require_auth_on_default_endpoint: true,
    restrict_env_auth_to_default_endpoint: true,
    speech_capable: true,
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    protocol: "openai" as const,
    default_endpoint: "https://openrouter.ai/api/v1",
    allowed_auth: ["environment", "inline"] as const,
    env_var: "OPENROUTER_API_KEY",
    env_configured: true,
    require_auth_on_default_endpoint: false,
    restrict_env_auth_to_default_endpoint: false,
    speech_capable: false,
  },
  {
    id: "anthropic",
    label: "Anthropic",
    protocol: "anthropic" as const,
    default_endpoint: "https://api.anthropic.com",
    allowed_auth: ["environment", "inline"] as const,
    env_var: "ANTHROPIC_API_KEY",
    env_configured: false,
    require_auth_on_default_endpoint: false,
    restrict_env_auth_to_default_endpoint: false,
    speech_capable: false,
  },
  {
    id: "google",
    label: "Google Gemini",
    protocol: "google" as const,
    default_endpoint: "https://generativelanguage.googleapis.com",
    allowed_auth: ["environment", "inline"] as const,
    env_var: "GOOGLE_API_KEY",
    env_configured: false,
    require_auth_on_default_endpoint: false,
    restrict_env_auth_to_default_endpoint: false,
    speech_capable: false,
  },
  {
    id: "ollama",
    label: "Ollama",
    protocol: "ollama" as const,
    default_endpoint: "http://localhost:11434",
    allowed_auth: ["inline", "none"] as const,
    env_var: null,
    env_configured: false,
    require_auth_on_default_endpoint: false,
    restrict_env_auth_to_default_endpoint: false,
    speech_capable: false,
  },
  {
    id: "openai-compatible",
    label: "Custom OpenAI-Compatible",
    protocol: "openai" as const,
    default_endpoint: "",
    allowed_auth: ["inline", "none"] as const,
    env_var: null,
    env_configured: false,
    require_auth_on_default_endpoint: false,
    restrict_env_auth_to_default_endpoint: false,
    speech_capable: false,
  },
];
const empty = {
  provider_specs: defaultSpecs,
  profiles: [],
  speech_auth: {},
  capabilities: { openai_environment_configured: false },
};
const profile = {
  id: "shared",
  name: "Shared OpenAI",
  provider: "openai",
  endpoint: "https://api.openai.com",
  model: "model",
  auth: "inline",
  credential_configured: true,
};
function response(value: unknown, status = 200) {
  return { ok: status === 200, status, json: async () => value } as Response;
}
beforeEach(() => vi.restoreAllMocks());
it("retains server credentials unless explicitly submitted, clears input after failure", async () => {
  const user = userEvent.setup();
  const calls: RequestInit[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_p: string, init: RequestInit) => {
      if (init.method === "PUT") {
        calls.push(init);
        return response({}, 400);
      }
      return response({ ...empty, profiles: [profile] });
    }),
  );
  render(<ModelProviders onDirtyChange={vi.fn()} />);
  await user.click(
    await screen.findByRole("button", { name: /Shared OpenAI/ }),
  );
  const credential = screen.getByLabelText("Replace credential");
  expect(credential).toHaveValue("");
  await user.clear(screen.getByLabelText("Display name"));
  await user.type(screen.getByLabelText("Display name"), "Renamed");
  await user.click(
    screen.getByRole("button", { name: "Save provider profile" }),
  );
  await screen.findByRole("alert");
  expect(JSON.parse(String(calls[0].body))).not.toHaveProperty("credential");
  await user.type(credential, "private-test-key");
  await user.click(
    screen.getByRole("button", { name: "Save provider profile" }),
  );
  await waitFor(() => expect(calls).toHaveLength(2));
  expect(credential).toHaveValue("");
  expect(screen.getByRole("alert")).not.toHaveTextContent("private-test-key");
  expect(sessionStorage.getItem("private-test-key")).toBeNull();
});
it("opens dedicated settings screens while voice is disconnected", async () => {
  const fetcher = vi.fn(async (path: string) =>
    response(
      path === "/api/settings/providers"
        ? empty
        : path === "/api/settings/speech"
          ? { providers: [] }
          : path === "/api/speech"
            ? { defaults: {} }
            : { requests: [] },
    ),
  );
  vi.stubGlobal("fetch", fetcher);
  render(
    <SettingsPanel wsUrl="" token="" wsState="disconnected" addLog={vi.fn()} />,
  );
  await screen.findByText("Global STT default");
  fireEvent.click(screen.getByRole("button", { name: /^Apps & Integrations/ }));
  await screen.findByRole("heading", { name: "Connect an agent", exact: true });
  expect(screen.queryByText("Spoken four-digit code")).not.toBeInTheDocument();
  expect(screen.queryByText("Global STT default")).not.toBeInTheDocument();
});

it("navigates from Plugins to Apps & Integrations via inline link and exposes General settings", async () => {
  const user = userEvent.setup();
  const fetcher = vi.fn(async (path: string) =>
    response(
      path === "/api/plugins"
        ? [
            {
              id: "openclaw",
              name: "OpenClaw",
              version: "1.0.0",
              capabilities: ["connector"],
              managed: true,
              enabled: true,
              status: "enabled",
              source: "bundled",
            },
          ]
        : path === "/api/agents"
          ? []
          : path === "/api/devices"
            ? []
            : path === "/api/settings/speech"
              ? { providers: [] }
              : path === "/api/speech"
                ? { defaults: {} }
                : { requests: [] },
    ),
  );
  vi.stubGlobal("fetch", fetcher);
  render(
    <SettingsPanel wsUrl="" token="" wsState="disconnected" addLog={vi.fn()} />,
  );
  await screen.findByText("Global STT default");

  expect(
    screen.queryByRole("button", { name: /^Access & security/ }),
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: /^Plugins/ }));
  await user.click(
    await screen.findByRole("button", { name: "Pair in Apps & Integrations" }),
  );
  await screen.findByRole("heading", { name: "Connect an agent", exact: true });

  await user.click(screen.getByRole("button", { name: /^General/ }));
  await screen.findByRole("heading", { name: "General", exact: true });
  expect(
    screen.getByRole("button", { name: "Edit pairing messages" }),
  ).toBeVisible();
});

it("focuses the committed Settings screen without stealing the next keyboard action", async () => {
  const user = userEvent.setup();
  const frames: FrameRequestCallback[] = [];
  vi.spyOn(window, "requestAnimationFrame").mockImplementation(callback => {
    frames.push(callback);
    return frames.length;
  });
  vi.stubGlobal("fetch", vi.fn(async (path: string) => response(
    path === "/api/settings/speech" ? { providers: [] } : { defaults: {} },
  )));
  render(<SettingsPanel wsUrl="" token="" wsState="disconnected" addLog={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: /^Text to speech/ }));
  expect(screen.getByRole("heading", { name: "Text to speech settings", exact: true })).toHaveFocus();
  const next = screen.getByRole("button", { name: /^Speech to text/ });
  next.focus();
  frames.forEach(callback => callback(0));
  expect(next).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("heading", { name: "Speech to text settings", exact: true })).toHaveFocus();
});


it("keeps the Settings section taglines when selection changes", async () => {
  vi.stubGlobal("fetch", vi.fn(async (path: string) => response(
    path === "/api/settings/speech" ? { providers: [] } : { defaults: {} },
  )));
  render(<SettingsPanel wsUrl="" token="" wsState="disconnected" addLog={vi.fn()} />);

  const nav = screen.getByRole("navigation", { name: "Settings sections" });
  const buttons = within(nav).getAllByRole("button");
  const taglines = buttons.map(button => button.querySelector("small")?.textContent);
  expect(taglines).toHaveLength(9);
  expect(within(nav).queryByRole("button", { name: /^(Speaker test|Announcements)\b/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "Announcement message" })).not.toBeInTheDocument();
  expect(within(nav).queryByRole("button", { name: /^Interfaces\b/i })).not.toBeInTheDocument();
  for (const tagline of taglines) expect(tagline).toMatch(/\S/);

  const tts = within(nav).getByRole("button", { name: /^Text to speech/ });
  fireEvent.click(tts);
  expect(tts).toHaveAttribute("aria-current", "page");
  expect(buttons.map(button => button.querySelector("small")?.textContent)).toEqual(taglines);
  await screen.findByText("Global TTS default");
  expect(screen.getByRole("textbox", { name: "Announcement message" })).toBeVisible();
});

it("keeps the TTS provider draft protected after saving the announcement message", async () => {
  vi.stubGlobal("fetch", vi.fn(async (path: string) => response(
    path === "/api/settings/speech" ? { providers: [] } : { defaults: {} },
  )));
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: vi.fn() });
  const confirmDiscard = vi.spyOn(window, "confirm").mockReturnValue(false);
  const user = userEvent.setup();
  render(<SettingsPanel wsUrl="" token="" wsState="disconnected" addLog={vi.fn()} />);
  await user.click(screen.getByRole("button", { name: /^Text to speech/ }));
  await screen.findByText("Global TTS default");
  await user.click(screen.getByRole("button", { name: /Add voice provider/ }));
  await user.type(screen.getByRole("textbox", { name: "Deployment ID", exact: true }), "draft-model");

  const message = screen.getByRole("textbox", { name: "Announcement message" });
  await user.clear(message);
  await user.type(message, "New test message");
  await user.click(screen.getByRole("button", { name: "Save message" }));
  expect(screen.getByText("Message saved")).toHaveAttribute("role", "status");

  await user.click(screen.getByRole("button", { name: /^Speech to text/ }));
  expect(confirmDiscard).toHaveBeenCalledWith("Discard unsaved Settings edits?");
  expect(screen.getByRole("textbox", { name: "Deployment ID", exact: true })).toHaveValue("draft-model");
});

it("allows custom host, port, and inline credential profile for openai STT", async () => {
  const user = userEvent.setup();
  const customProfile = {
    id: "custom-gw",
    name: "Custom OpenAI Gateway",
    provider: "openai",
    endpoint: "http://localhost:8000",
    model: "whisper-large-v3-turbo",
    auth: "inline",
    credential_configured: true,
  };
  const calls: Array<{ path: string; body: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init?: RequestInit) => {
      if (init?.method === "PUT") {
        calls.push({ path, body: JSON.parse(String(init.body)) });
        return response({ providers: [] });
      }
      if (path === "/api/settings/providers") {
        return response({ ...empty, profiles: [customProfile] });
      }
      if (path === "/api/settings/speech") {
        return response({
          providers: [],
          adapters: {
            stt: ["openai", "wyoming"],
            tts: ["openai", "wyoming"],
            realtime: ["openai"],
          },
        });
      }
      return response({ defaults: {} });
    }),
  );
  render(<SettingsPanel wsUrl="" token="" wsState="disconnected" addLog={vi.fn()} />);
  await screen.findByText("Global STT default");
  await user.click(screen.getByRole("button", { name: /Add voice provider/ }));
  await user.type(screen.getByLabelText("Deployment ID"), "custom-stt");
  await user.selectOptions(screen.getByLabelText("Adapter"), "openai");
  const hostInput = screen.getByLabelText("Host");
  const portInput = screen.getByLabelText("Port");
  expect(hostInput).not.toHaveAttribute("readonly");
  expect(portInput).not.toHaveAttribute("readonly");
  await user.clear(hostInput);
  await user.type(hostInput, "localhost");
  await user.clear(portInput);
  await user.type(portInput, "8000");
  await user.type(screen.getByLabelText("Model"), "whisper-large-v3-turbo");
  await user.selectOptions(screen.getByLabelText("Credential profile"), "custom-gw");
  await user.click(screen.getByRole("button", { name: "Save voice provider" }));
  await waitFor(() => expect(calls).toHaveLength(2));
  expect(calls[0]).toEqual({
    path: "/api/settings/speech/custom-stt",
    body: {
      id: "custom-stt",
      kind: "stt",
      adapter: "openai",
      model: "whisper-large-v3-turbo",
      host: "localhost",
      port: 8000,
      voices: [],
    },
  });
  expect(calls[1]).toEqual({
    path: "/api/settings/providers/speech-auth",
    body: { backend_id: "custom-stt", profile_id: "custom-gw" },
  });
});

it("allows custom host, port, and credential profile for openai realtime", async () => {
  const user = userEvent.setup();
  const customProfile = {
    id: "custom-rt",
    name: "Custom Realtime Gateway",
    provider: "openai",
    endpoint: "https://realtime.example.com",
    model: "gpt-live-1",
    auth: "inline",
    credential_configured: true,
  };
  const calls: Array<{ path: string; body: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init?: RequestInit) => {
      if (init?.method === "PUT") {
        calls.push({ path, body: JSON.parse(String(init.body)) });
        return response({ providers: [] });
      }
      if (path === "/api/settings/providers") {
        return response({ ...empty, profiles: [customProfile] });
      }
      if (path === "/api/settings/speech") {
        return response({
          providers: [],
          adapters: {
            stt: ["openai", "wyoming"],
            tts: ["openai", "wyoming"],
            realtime: ["openai"],
          },
        });
      }
      return response({ defaults: {} });
    }),
  );
  render(<SettingsPanel wsUrl="" token="" wsState="disconnected" addLog={vi.fn()} />);
  await screen.findByText("Global STT default");
  await user.click(screen.getByRole("button", { name: /^Realtime/ }));
  await screen.findByText("Global REALTIME default");
  await user.click(screen.getByRole("button", { name: /Add voice provider/ }));
  await user.type(screen.getByLabelText("Deployment ID"), "custom-live");
  const hostInput = screen.getByLabelText("Host");
  const portInput = screen.getByLabelText("Port");
  expect(hostInput).not.toHaveAttribute("readonly");
  expect(portInput).not.toHaveAttribute("readonly");
  await user.clear(hostInput);
  await user.type(hostInput, "realtime.example.com");
  await user.clear(portInput);
  await user.type(portInput, "8443");
  await user.type(screen.getByLabelText("Model"), "gpt-live-custom");
  await user.selectOptions(screen.getByLabelText("Credential profile"), "custom-rt");
  await user.click(screen.getByRole("button", { name: "Save voice provider" }));
  await waitFor(() => expect(calls).toHaveLength(2));
  expect(calls[0]).toEqual({
    path: "/api/settings/speech/custom-live",
    body: {
      id: "custom-live",
      kind: "realtime",
      adapter: "openai",
      model: "gpt-live-custom",
      host: "realtime.example.com",
      port: 8443,
      voices: ["marin"],
    },
  });
  expect(calls[1]).toEqual({
    path: "/api/settings/providers/speech-auth",
    body: { backend_id: "custom-live", profile_id: "custom-rt" },
  });
});

it("renders provider dropdown, default endpoints, and auth modes dynamically from provider_specs", async () => {
  const user = userEvent.setup();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(empty)),
  );
  render(<ModelProviders onDirtyChange={vi.fn()} />);
  const addButton = await screen.findByRole("button", { name: "+ Add provider profile" });
  await user.click(addButton);

  const providerSelect = screen.getByLabelText("Provider") as HTMLSelectElement;
  expect(Array.from(providerSelect.options).map((o) => [o.value, o.textContent])).toEqual([
    ["openai", "OpenAI"],
    ["openrouter", "OpenRouter"],
    ["anthropic", "Anthropic"],
    ["google", "Google Gemini"],
    ["ollama", "Ollama"],
    ["openai-compatible", "Custom OpenAI-Compatible"],
  ]);

  const endpointInput = screen.getByLabelText("Endpoint") as HTMLInputElement;
  const authSelect = screen.getByLabelText("Authentication") as HTMLSelectElement;
  expect(endpointInput.value).toBe("https://api.openai.com");
  expect(Array.from(authSelect.options).map((o) => o.value)).toEqual(["environment", "inline"]);

  await user.selectOptions(providerSelect, "openrouter");
  expect(endpointInput.value).toBe("https://openrouter.ai/api/v1");
  expect(Array.from(authSelect.options).map((o) => o.textContent)).toEqual([
    "Server OPENROUTER_API_KEY",
    "Saved server credential",
  ]);
  expect(screen.getByText("Environment credential configured.")).toBeInTheDocument();

  await user.selectOptions(providerSelect, "ollama");
  expect(endpointInput.value).toBe("http://localhost:11434");
  expect(authSelect.value).toBe("none");
  expect(Array.from(authSelect.options).map((o) => o.value)).toEqual(["inline", "none"]);

  await user.selectOptions(providerSelect, "openai-compatible");
  expect(endpointInput.value).toBe("");
  expect(endpointInput.placeholder).toBe("https://example.com/v1");
  expect(Array.from(authSelect.options).map((o) => o.value)).toEqual(["inline", "none"]);
});

test("renders automatic Local and Cloud locality pills on model provider tiles and live endpoint editor", async () => {
  const user = userEvent.setup();
  const localProfile = {
    id: "lan-ollama",
    name: "LAN Ollama",
    provider: "ollama",
    endpoint: "http://192.168.1.50:11434",
    model: "llama3.2",
    auth: "none" as const,
    credential_configured: false,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          ...empty,
          profiles: [profile, localProfile],
        }),
        { status: 200 },
      ),
    ),
  );
  render(<ModelProviders onDirtyChange={() => {}} />);

  const cloudTile = (await screen.findByText("Shared OpenAI")).closest("button")!;
  const localTile = screen.getByText("LAN Ollama").closest("button")!;
  expect(within(cloudTile).getByText("Cloud")).toHaveAttribute("data-locality", "cloud");
  expect(within(localTile).getByText("Local")).toHaveAttribute("data-locality", "local");

  await user.click(cloudTile);
  const endpointInput = screen.getByLabelText("Endpoint") as HTMLInputElement;
  const endpointField = endpointInput.closest(".settings-field") as HTMLElement;
  expect(within(endpointField).getByText("Cloud")).toHaveAttribute("data-locality", "cloud");

  await user.clear(endpointInput);
  await user.type(endpointInput, "http://100.101.5.2:11434");
  expect(within(endpointField).getByText("Local")).toHaveAttribute("data-locality", "local");
});

test("supports decoupled providers with Refresh models and manual + Add model for typed LLM/STT/TTS/Live models", async () => {
  const user = userEvent.setup();
  const speechProvider = {
    id: "speech-hub",
    name: "Speech Hub",
    provider: "openai-compatible",
    endpoint: "https://api.vauxr.ai/v1",
    model: "",
    models: [{ id: "parakeet-tdt-0.6b-v3-gpu", kind: "stt" as const, voices: [] }],
    auth: "inline" as const,
    credential_configured: true,
  };
  let savedBody: Record<string, unknown> | null = null;
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/discover")) {
        return new Response(
          JSON.stringify({
            models: ["kokoro-82m", "voxtral-realtime"],
            discovered: [
              { id: "kokoro-82m", kind: "tts", voices: ["af_heart"] },
              { id: "voxtral-realtime", kind: "live", voices: ["marin"] },
            ],
            source: "openai-models",
          }),
          { status: 200 },
        );
      }
      if (init?.method === "PUT") {
        savedBody = JSON.parse(String(init.body));
        return new Response(
          JSON.stringify({
            ...empty,
            profiles: [{ ...speechProvider, ...savedBody }],
          }),
          { status: 200 },
        );
      }
      return new Response(
        JSON.stringify({ ...empty, profiles: [speechProvider] }),
        { status: 200 },
      );
    }),
  );

  render(<ModelProviders onDirtyChange={() => {}} />);
  const hubTile = (await screen.findByText("Speech Hub")).closest("button")!;
  expect(within(hubTile).getByText("1 model · STT")).toBeInTheDocument();
  expect(within(hubTile).queryByText("parakeet-tdt-0.6b-v3-gpu")).not.toBeInTheDocument();
  await user.click(hubTile);

  // Auto-discover merges typed models without dropping existing sleeping GPU model.
  await user.click(screen.getByRole("button", { name: "Refresh models" }));
  const modelsList = await screen.findByRole("list");
  expect(within(modelsList).getByText("kokoro-82m")).toBeInTheDocument();
  expect(within(modelsList).getByText("voxtral-realtime")).toBeInTheDocument();
  expect(within(modelsList).getByText("parakeet-tdt-0.6b-v3-gpu")).toBeInTheDocument();

  // Manual + Add model supports TTS with custom voices.
  await user.type(screen.getByLabelText("Add model ID"), "custom-tts-gpu");
  await user.selectOptions(screen.getByLabelText("Model kind"), "tts");
  await user.type(screen.getByLabelText("Voices (comma-separated)"), "af_bella, cedar");
  await user.click(screen.getByRole("button", { name: "+ Add model" }));
  expect(screen.getByText("custom-tts-gpu")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Save provider profile" }));
  await waitFor(() => expect(savedBody).not.toBeNull());
  expect(savedBody).not.toHaveProperty("model");
  expect(savedBody?.models).toEqual([
    { id: "parakeet-tdt-0.6b-v3-gpu", kind: "stt", voices: [] },
    { id: "kokoro-82m", kind: "tts", voices: ["af_heart"] },
    { id: "voxtral-realtime", kind: "live", voices: ["marin"] },
    { id: "custom-tts-gpu", kind: "tts", voices: ["af_bella", "cedar"] },
  ]);
});
