import { act, renderHook, waitFor } from "@testing-library/react";
import { useMicCalibration } from "./useMicCalibration";

afterEach(() => vi.unstubAllGlobals());

function mockPermission(state: PermissionState) {
  const status = Object.assign(new EventTarget(), { state });
  const query = vi.fn(async () => status);
  vi.stubGlobal("navigator", { permissions: { query } });
  return { query, change: (value: PermissionState) => {
    status.state = value;
    status.dispatchEvent(new Event("change"));
  } };
}

test("only calibrates with an existing grant and stops synchronously on mute", async () => {
  const { query, change } = mockPermission("prompt");
  const monitor = vi.fn(async (_signal: AbortSignal) => {});
  const { result, rerender } = renderHook(({ enabled }) => useMicCalibration(enabled, monitor), {
    initialProps: { enabled: true },
  });
  await waitFor(() => expect(query).toHaveBeenCalledWith({ name: "microphone" }));
  expect(monitor).not.toHaveBeenCalled();
  act(() => change("granted"));
  await waitFor(() => expect(monitor).toHaveBeenCalledOnce());
  const [[signal]] = monitor.mock.calls;
  act(() => result.current());
  expect(signal.aborted).toBe(true);
  rerender({ enabled: false });
  act(() => change("granted"));
  expect(monitor).toHaveBeenCalledOnce();
});

test("revoked or late permission never leaves calibration running", async () => {
  const { change } = mockPermission("granted");
  const monitor = vi.fn(async (_signal: AbortSignal) => {});
  const { rerender } = renderHook(({ enabled }) => useMicCalibration(enabled, monitor), {
    initialProps: { enabled: true },
  });
  await waitFor(() => expect(monitor).toHaveBeenCalledOnce());
  act(() => change("denied"));
  expect(monitor.mock.calls[0][0].aborted).toBe(true);

  let resolve!: (permission: EventTarget & { state: string }) => void;
  const query = vi.fn(() => new Promise<typeof permission>(done => { resolve = done; }));
  const permission = Object.assign(new EventTarget(), { state: "granted" });
  vi.stubGlobal("navigator", { permissions: { query } });
  rerender({ enabled: false });
  rerender({ enabled: true });
  await waitFor(() => expect(query).toHaveBeenCalledOnce());
  rerender({ enabled: false });
  await act(async () => resolve(permission));
  expect(monitor).toHaveBeenCalledOnce();
});
