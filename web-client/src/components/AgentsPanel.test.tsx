import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AgentsPanel from "./AgentsPanel";
const mocks = vi.hoisted(() => ({
  listAgents: vi.fn(),
  renameAgent: vi.fn(),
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
