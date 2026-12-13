import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AssistantControls from "./AssistantControls";

afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

test("sends real text operation over device WS, shows response and never requests voice", async () => {
  const sendText = vi.fn(async (_text: string) => ({
    requestId: "a".repeat(32),
    text: "Text-only response",
  }));
  const props = { browserId: "B1", connected: true, sendText };
  const user = userEvent.setup();
  const getUserMedia = vi.fn();
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
  const { rerender } = render(<AssistantControls {...props} connected={false} />);
  const input = screen.getByLabelText("Message");
  expect(input).not.toBeVisible();
  await user.click(screen.getByText("Chat", { exact: true }));
  const send = screen.getByRole("button", { name: "Send text" });
  expect(input).toBeDisabled();
  expect(send).toBeDisabled();
  rerender(<AssistantControls {...props} transcript={[{ id: "old", text: "Previous transcript" }]} />);
  expect(screen.getByRole("list", { name: "Conversation transcript" })).toHaveTextContent("Previous transcript");
  await user.type(input, "  ");
  expect(send).toBeDisabled();
  await user.clear(input);
  await user.type(input, "Explain the name");
  fireEvent.compositionStart(input);
  fireEvent.submit(input.closest("form")!);
  expect(sendText).not.toHaveBeenCalled();
  fireEvent.compositionEnd(input);
  await user.keyboard("{Enter}");
  expect(await screen.findByLabelText("Agent text response")).toHaveTextContent("Agent: Text-only response");
  expect(screen.getByText("You: Explain the name")).toBeVisible();
  expect(sendText).toHaveBeenCalledWith("Explain the name", { signal: expect.any(AbortSignal) });
  expect(getUserMedia).not.toHaveBeenCalled();
  expect(screen.queryByRole("combobox", { name: "Conversation agent" })).not.toBeInTheDocument();
  expect(screen.queryByText(/confirm/i)).not.toBeInTheDocument();
  await user.type(input, "One more");
  await user.click(send);
  await waitFor(() => expect(sendText).toHaveBeenCalledTimes(2));
});
