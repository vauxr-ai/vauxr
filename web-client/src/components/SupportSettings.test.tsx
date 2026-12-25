import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import SupportSettings from "./SupportSettings";

it("loads a persisted profile reference, allows OpenAI profiles, and flags unsupported providers", async () => {
  const user = userEvent.setup();
  let lastSavedId = "";
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => ({
    ok: true, status: 200, json: async () => {
      if (path === "/api/settings/providers") {
        return {
          profiles: [
            { id: "local", name: "Local fixture", provider: "ollama" },
            { id: "luna", name: "OpenAI GPT-6 Luna", provider: "openai" },
            { id: "claude", name: "Anthropic fixture", provider: "anthropic" },
          ],
        };
      }
      if (init?.method === "POST") {
        lastSavedId = JSON.parse(String(init.body)).profile_id;
        return { profile_id: lastSavedId, status: lastSavedId === "claude" ? "unsupported" : "configured" };
      }
      return { profile_id: "local", status: "configured" };
    },
  } as Response));
  vi.stubGlobal("fetch", fetcher);
  render(<SupportSettings agentId="household" />);
  await waitFor(() => expect(screen.getByLabelText("Model provider")).toBeEnabled());
  expect(screen.getByLabelText("Model profile")).toHaveValue("local");
  expect(screen.getByRole("option", { name: "OpenAI GPT-6 Luna" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "Anthropic fixture (unsupported for this agent)" })).toBeInTheDocument();

  await user.selectOptions(screen.getByLabelText("Model profile"), "luna");
  await user.click(screen.getByRole("button", { name: "Save agent runtime" }));
  await screen.findByText(/Saved\. Configured\./);
  const posts = fetcher.mock.calls.filter(c => c[1]?.method === "POST");
  expect(posts[0][0]).toBe("/api/local-agents/household/runtime");
  expect(JSON.parse(String(posts[0][1]?.body))).toEqual({ profile_id: "luna" });

  await user.selectOptions(screen.getByLabelText("Model profile"), "claude");
  await user.click(screen.getByRole("button", { name: "Save agent runtime" }));
  await screen.findByText(/Unsupported: The selected model profile cannot run this agent/);
});
