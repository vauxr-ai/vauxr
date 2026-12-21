import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ModelProviders } from "./ProviderSettings";
import PluginSettings from "./PluginSettings";
import SettingsPanel from "./SettingsPanel";
const empty = {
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
it("shows empty plugin catalog with no fabricated controls", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response({ plugins: [] })),
  );
  render(<PluginSettings onDirtyChange={vi.fn()} />);
  await screen.findByText("No plugin settings registered");
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Save plugin settings" }),
  ).not.toBeInTheDocument();
});
it("renders declared settings and submits secrets separately", async () => {
  const user = userEvent.setup();
  const plugin = {
    id: "registered",
    name: "Registered plugin",
    fields: [
      {
        key: "enabled",
        label: "Enabled",
        type: "boolean",
        choices: [],
        required: false,
      },
      {
        key: "key",
        label: "Private key",
        type: "secret",
        choices: [],
        required: false,
      },
    ],
    values: { enabled: false },
    secrets: { key: true },
  };
  const fetcher = vi.fn(async () => response({ plugins: [plugin] }));
  vi.stubGlobal("fetch", fetcher);
  render(<PluginSettings onDirtyChange={vi.fn()} />);
  await screen.findByText("Registered plugin");
  await user.click(screen.getByLabelText("Enabled"));
  await user.type(screen.getByLabelText("Private key"), "replacement");
  await user.click(
    screen.getByRole("button", { name: "Save plugin settings" }),
  );
  await screen.findByText("Plugin settings saved.");
  const put = fetcher.mock.calls.find(
    (c) => (c as unknown as [string, RequestInit])[1]?.method === "PUT",
  ) as unknown as [string, RequestInit];
  expect(JSON.parse(String(put[1].body))).toEqual({
    values: { enabled: true },
    secrets: { key: "replacement" },
    clear_secrets: [],
  });
  expect(screen.getByLabelText("Private key")).toHaveValue("");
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

it("keeps another plugin’s unsaved form when one plugin saves", async () => {
  const user = userEvent.setup();
  const plugins = ["first", "second"].map((id) => ({
    id,
    name: id,
    fields: [
      {
        key: "label",
        label: `${id} label`,
        type: "string",
        choices: [],
        required: false,
      },
    ],
    values: { label: "saved" },
    secrets: {},
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_path: string, init?: RequestInit) =>
      response({
        plugins:
          init?.method === "PUT"
            ? plugins.map((p) =>
                p.id === "first"
                  ? { ...p, values: { label: "first draft" } }
                  : p,
              )
            : plugins,
      }),
    ),
  );
  render(<PluginSettings onDirtyChange={vi.fn()} />);
  await screen.findByText("first", { selector: "h3" });
  await user.clear(screen.getByLabelText("first label"));
  await user.type(screen.getByLabelText("first label"), "first draft");
  await user.clear(screen.getByLabelText("second label"));
  await user.type(screen.getByLabelText("second label"), "second draft");
  await user.click(
    screen.getAllByRole("button", { name: "Save plugin settings" })[0],
  );
  await screen.findByText("Plugin settings saved.");
  expect(screen.getByLabelText("second label")).toHaveValue("second draft");
  expect(screen.getByText("Unsaved plugin edits")).toBeInTheDocument();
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
            stt: ["openai", "parakeet-v3", "whisper", "wyoming"],
            tts: ["kokoro", "openai", "piper", "wyoming"],
            realtime: ["openai", "openai-live"],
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
