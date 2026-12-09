import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import CompanionControls from "./CompanionControls";
import { setCsrf } from "../auth/api";

const agents = [{ id: "agent", name: "Household" }, { id: "other", name: "Workshop" }];
const listAgents = vi.fn(async () => agents);
vi.mock("../hooks/useAgents", () => ({ useAgents: () => ({ listAgents }) }));
const credential = () => "browser-private";
function setup() {
  const fetcher = vi.fn(async (path: string, _init?: RequestInit) => {
    const response = path.endsWith("/speech") ? { policy: { agent_id: "agent" } }
      : {};
    return new Response(JSON.stringify(response), { status: 200 });
  });
  vi.stubGlobal("fetch", fetcher); setCsrf("csrf");
  return fetcher;
}
const props = { browserId: "B1", connected: true, credential, epoch: 1, onSwitch: vi.fn() };

afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

test("switch affects only proven browser and reconnect refreshes routing without publishing page state or accessing the mic", async () => {
  const fetcher = setup(); const user = userEvent.setup();
  const getUserMedia = vi.fn(); vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
  const mounted = render(<CompanionControls {...props} />);
  const dropdown = screen.getByRole("combobox", { name: "Conversation agent" });
  expect(dropdown).toHaveAccessibleDescription("Select a conversation agent for this browser.");
  await waitFor(() => expect(dropdown).toHaveValue("agent"));
  const selectedOption = screen.getByRole("option", { name: "Household", selected: true });
  expect(screen.getAllByText("Household", { exact: true })).toEqual([selectedOption]);
  expect(dropdown).not.toHaveAccessibleDescription();
  await user.selectOptions(dropdown, "other");
  await waitFor(() => expect(props.onSwitch).toHaveBeenCalledTimes(1));
  const selection = fetcher.mock.calls.find(([path]) => path.endsWith("/select"));
  expect(JSON.parse(String(selection?.[1]?.body))).toEqual({ browser_id: "B1", agent_id: "other" });
  expect(fetcher.mock.calls.some(([path]) => path.includes("activate"))).toBe(false);
  const before = fetcher.mock.calls.filter(([path]) => path.endsWith("/speech")).length;
  mounted.rerender(<CompanionControls {...props} epoch={2} />);
  await waitFor(() => expect(fetcher.mock.calls.filter(([path]) => path.endsWith("/speech"))).toHaveLength(before + 1));
  expect(fetcher.mock.calls.filter(([path]) => path.includes("/companion/")).map(([path]) => path))
    .toEqual(["/api/companion/select"]);
  const headers = new Headers(selection?.[1]?.headers);
  expect(headers.get("X-Vauxr-Browser")).toBe("browser-private");
  expect(headers.get("X-CSRF-Token")).toBe("csrf");
  expect(String(selection?.[1]?.body)).not.toContain("browser-private");
  expect(getUserMedia).not.toHaveBeenCalled();
});

test("sends real text operation with browser proof, shows response and never requests voice", async () => {
  const fetcher = setup();
  fetcher.mockImplementation(async (path: string, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body || "{}"));
    return new Response(JSON.stringify(path.endsWith("/chat")
      ? { request_id: body.request_id, text: "Text-only response" }
      : path.endsWith("/speech") ? { policy: { agent_id: "agent" } } : { revision: "r" }), { status: 200 });
  });
  const user = userEvent.setup();
  const getUserMedia = vi.fn();
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
  const { rerender } = render(<CompanionControls {...props} connected={false} />);
  const input = screen.getByLabelText("Message");
  expect(input).not.toBeVisible();
  await user.click(screen.getByText("Chat", { exact: true }));
  const send = screen.getByRole("button", { name: "Send text" });
  expect(input).toBeDisabled();
  expect(send).toBeDisabled();
  rerender(<CompanionControls {...props} transcript={[{ id: "old", text: "Previous transcript" }]} />);
  expect(screen.getByRole("list", { name: "Conversation transcript" })).toHaveTextContent("Previous transcript");
  await user.type(input, "  ");
  expect(send).toBeDisabled();
  await user.clear(input);
  await user.type(input, "Explain the name");
  fireEvent.compositionStart(input);
  fireEvent.submit(input.closest("form")!);
  expect(fetcher.mock.calls.some(([path]) => path.endsWith("/chat"))).toBe(false);
  fireEvent.compositionEnd(input);
  await user.keyboard("{Enter}");
  expect(await screen.findByLabelText("Agent text response")).toHaveTextContent("Agent: Text-only response");
  expect(screen.getByText("You: Explain the name")).toBeVisible();
  const call = fetcher.mock.calls.find(([path]) => path.endsWith("/chat"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ browser_id: "B1", request_id: expect.stringMatching(/^[a-f0-9]{32}$/), text: "Explain the name" });
  expect(new Headers(call[1]?.headers).get("X-Vauxr-Browser")).toBe("browser-private");
  expect(getUserMedia).not.toHaveBeenCalled();
  expect(props.onSwitch).not.toHaveBeenCalled();
  expect(screen.queryByText(/confirm/i)).not.toBeInTheDocument();
  await user.type(input, "One more");
  await user.click(send);
  await waitFor(() => expect(fetcher.mock.calls.filter(([path]) => path.endsWith("/chat"))).toHaveLength(2));
});
