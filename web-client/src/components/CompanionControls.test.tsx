import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import CompanionControls from "./CompanionControls";
import { setCsrf } from "../auth/api";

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
const props = { browserId: "B1", connected: true, credential };

afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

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
  expect(screen.queryByRole("combobox", {name: "Conversation agent"})).not.toBeInTheDocument();
  expect(screen.queryByText(/confirm/i)).not.toBeInTheDocument();
  await user.type(input, "One more");
  await user.click(send);
  await waitFor(() => expect(fetcher.mock.calls.filter(([path]) => path.endsWith("/chat"))).toHaveLength(2));
});
