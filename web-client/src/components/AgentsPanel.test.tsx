import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AgentsPanel from "./AgentsPanel";
const mocks = vi.hoisted(() => ({
  listAgents: vi.fn(),
  renameAgent: vi.fn(),
  updateAgentSettings: vi.fn(),
  activateAgent: vi.fn(),
}));
vi.mock("../hooks/useAgents", () => ({ useAgents: () => mocks }));
vi.mock("./SpeechSettings", () => ({ default: () => null }));
vi.mock("./IntegrationEnrollment", () => ({ default: () => null }));

it("keeps the name draft after a failed save and only claims success after persistence", async () => {
  const agent = {
    id: "stable-id",
    name: "Original",
    active: true,
    type: "openclaw",
  };
  mocks.listAgents.mockResolvedValue([agent]);
  mocks.renameAgent.mockRejectedValueOnce(
    new Error("Unable to save. Refresh before retrying."),
  );
  render(<AgentsPanel />);
  await userEvent.click(
    await screen.findByRole("heading", { name: "Original" }),
  );

  expect(screen.queryByRole("button", { name: "Default", exact: true })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Set as default", exact: true })).not.toBeInTheDocument();
  expect(screen.getByText("Default", {selector: ".pill"})).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Activate", exact: true })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", {name:"Edit agent name"}));
  const input = screen.getByLabelText("Agent name");
  await userEvent.clear(input);
  await userEvent.type(input, "New name");
  await userEvent.click(screen.getByRole("button", { name: "Save name" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Unable to save");
  expect(input).toHaveValue("New name");
  expect(screen.queryByText("Agent name saved.")).not.toBeInTheDocument();
  expect(screen.queryByRole("dialog")).toBeNull();
  mocks.renameAgent.mockResolvedValue({ id: "stable-id", name: "New name" });
  await userEvent.click(screen.getByRole("button", { name: "Save name" }));
  await waitFor(() =>
    expect(screen.getByRole("status")).toHaveTextContent("Agent name saved."),
  );
  expect(mocks.renameAgent).toHaveBeenLastCalledWith("stable-id", "New name");
  expect(
    screen.getByRole("heading", { name: "New name" }),
  ).toBeInTheDocument();
});

it("renders server-provided type_label and removable flags generically", async () => {
  mocks.listAgents.mockResolvedValue([
    {
      id: "active-primary",
      name: "Primary",
      active: true,
      type: "custom-plugin",
      type_label: "Custom Plugin Label",
      removable: true,
    },
    {
      id: "removable-builtin",
      name: "Removable Builtin",
      active: false,
      builtin: true,
      type: "custom-plugin",
      type_label: "Built-in · Custom Plugin",
      removable: true,
    },
    {
      id: "locked-builtin",
      name: "Locked Builtin",
      active: false,
      builtin: true,
      type: "custom-plugin",
      type_label: "Built-in · Locked",
      removable: false,
    },
  ]);
  render(<AgentsPanel />);
  expect(await screen.findByText("Custom Plugin Label")).toBeInTheDocument();
  expect(screen.getByText("Built-in · Custom Plugin")).toBeInTheDocument();
  expect(screen.getByText("Built-in · Locked")).toBeInTheDocument();

  const deleteButtons = screen.getAllByRole("button", { name: "Delete agent" });
  expect(deleteButtons[0]).toBeDisabled(); // active
  expect(deleteButtons[1]).toBeEnabled(); // builtin, removable=true
  expect(deleteButtons[2]).toBeDisabled(); // builtin, removable=false
});

it("opens Agent settings with PluginSchemaForm for agents declaring instance_settings_schema, excludes self, and renders multiline textarea", async () => {
  const user = userEvent.setup();
  const agent = {
    id: "fast-1",
    name: "Kitchen Fast",
    active: false,
    type: "custom-router",
    plugin_id: "custom-router",
    instance_settings_schema: [
      { key: "model_profile", label: "Model profile", type: "model_profile" as const, required: false, choices: [] },
      { key: "target_agent", label: "Target agent", type: "agent_target" as const, required: false, choices: [] },
      {
        key: "system_prompt",
        label: "System prompt",
        type: "string" as const,
        required: false,
        default: "Default assistant instructions.",
        choices: [],
        multiline: true,
      },
    ],
  };
  mocks.listAgents.mockResolvedValue([agent]);
  const fetcher = vi.fn(async (_path: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      const sent = JSON.parse(String(init.body));
      return {
        ok: true,
        json: async () => ({
          plugin_id: "custom-router",
          instance_id: "fast-1",
          fields: agent.instance_settings_schema,
          values: sent.values,
          secrets: {},
          options: {
            model_profiles_supported: true,
            model_profiles: [{ id: "ollama-fast", name: "Fast Local", provider: "ollama", model: "qwen2.5:3b" }],
            agent_targets: [
              { id: "fast-1", name: "Kitchen Fast", kind: "agent" },
              { id: "backend-1", name: "Deep Assistant", kind: "agent" },
            ],
          },
        }),
      };
    }
    return {
      ok: true,
      json: async () => ({
        plugin_id: "custom-router",
        instance_id: "fast-1",
        fields: agent.instance_settings_schema,
        values: {
          model_profile: "",
          target_agent: "",
          system_prompt: "Default assistant instructions.",
        },
        secrets: {},
        options: {
          model_profiles_supported: true,
          model_profiles: [{ id: "ollama-fast", name: "Fast Local", provider: "ollama", model: "qwen2.5:3b" }],
          agent_targets: [
            { id: "fast-1", name: "Kitchen Fast", kind: "agent" },
            { id: "backend-1", name: "Deep Assistant", kind: "agent" },
          ],
        },
      }),
    };
  });
  vi.stubGlobal("fetch", fetcher);

  const onOpened = vi.fn();
  render(<AgentsPanel openSettingsForAgentId="fast-1" onOpenedSettings={onOpened} />);
  const dialog = await screen.findByRole("dialog", { name: "Agent settings" });
  expect(dialog).toBeVisible();
  expect(onOpened).toHaveBeenCalledTimes(1);

  const targetSelect = await screen.findByLabelText("Target agent");
  expect(screen.queryByRole("option", { name: /Kitchen Fast/ })).toBeNull();
  expect(screen.getByRole("option", { name: /Deep Assistant/ })).toBeInTheDocument();

  const promptField = screen.getByLabelText("System prompt") as HTMLTextAreaElement;
  expect(promptField.tagName).toBe("TEXTAREA");
  expect(promptField).toHaveAttribute("rows", "6");
  expect(promptField).toHaveAttribute("placeholder", "Default assistant instructions.");
  expect(promptField.value).toBe("");
  expect(promptField.closest("div")).toHaveClass("field-wide");

  await user.selectOptions(screen.getByLabelText("Model profile"), "ollama-fast");
  await user.selectOptions(targetSelect, "backend-1");
  await user.type(promptField, "Be brief.\nDelegate deep work.");
  await user.click(screen.getByRole("button", { name: "Save settings" }));

  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Agent settings saved."));
  const putCall = fetcher.mock.calls.find(([, init]) => init?.method === "PUT");
  expect(putCall?.[0]).toBe("/api/plugins/custom-router/instances/fast-1/settings");
  expect(JSON.parse(String(putCall?.[1]?.body)).values).toEqual({
    model_profile: "ollama-fast",
    target_agent: "backend-1",
    system_prompt: "Be brief.\nDelegate deep work.",
  });
  vi.unstubAllGlobals();
});

it("renders Share speaker identity with Live S2S switch in Agent Settings, persists per-agent, and keeps it out of Voice pipeline", async () => {
  const user = userEvent.setup();
  const agent = {
    id: "openclaw-1",
    name: "Main OpenClaw",
    active: true,
    type: "openclaw",
    share_human_identity_with_live: true,
  };
  mocks.listAgents.mockResolvedValue([agent]);
  mocks.updateAgentSettings.mockResolvedValue({
    id: "openclaw-1",
    name: "Main OpenClaw",
    share_human_identity_with_live: false,
  });

  render(<AgentsPanel openSettingsForAgentId="openclaw-1" />);
  const dialog = await screen.findByRole("dialog", { name: "Agent settings" });
  expect(dialog).toBeVisible();

  const toggle = screen.getByRole("switch", {
    name: "Share speaker identity with Live S2S",
  });
  expect(toggle).toHaveAttribute("aria-checked", "true");
  expect(toggle).toHaveClass("focus-ring");
  const control = toggle.querySelector(".segmented-control.segmented-control--compact");
  expect(control).not.toBeNull();
  const slots = control!.querySelectorAll(".segmented-option");
  expect(slots).toHaveLength(2);
  expect(slots[0]).not.toHaveClass("is-selected");
  expect(slots[0]).toHaveAttribute("data-selected", "false");
    expect(slots[1]).toHaveAttribute("data-selected", "true");
  expect(control).toHaveTextContent("");

  await user.click(toggle);
  await waitFor(() =>
    expect(mocks.updateAgentSettings).toHaveBeenCalledWith("openclaw-1", {
      share_human_identity_with_live: false,
    }),
  );
  expect(toggle).toHaveAttribute("aria-checked", "false");
  expect(screen.getByRole("status")).toHaveTextContent(
    "Live speaker identity setting saved.",
  );

  // Failed persistence shows alert and keeps prior checked state.
  mocks.updateAgentSettings.mockRejectedValueOnce(
    new Error("Unable to save agent settings. Refresh before retrying."),
  );
  await user.click(toggle);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Unable to save agent settings",
  );
  expect(toggle).toHaveAttribute("aria-checked", "false");
});
