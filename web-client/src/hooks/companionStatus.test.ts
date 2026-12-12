import { companionStatus } from "./companionStatus";
const ready = {
  connected: true,
  capturing: false,
  enrolling: false,
  state: "connected" as const,
  realtime: "stopped" as const,
  outputMuted: false,
};
it("distinguishes pending connection, failures and output mute without claiming the microphone is off during capture", () => {
  expect(
    companionStatus({ ...ready, connected: false, state: "connecting" }),
  ).toBe("Connecting · Mic off");
  expect(companionStatus({ ...ready, connected: false, enrolling: true })).toBe(
    "Connecting · Mic off",
  );
  expect(
    companionStatus({ ...ready, state: "connecting", error: "failure" }),
  ).toBe("Connection failed · Mic off");
  expect(companionStatus({ ...ready, capturing: true, error: "failure" })).toBe(
    "Connection failed · Mic active",
  );
  expect(
    companionStatus({ ...ready, connected: false, capturing: true }),
  ).not.toContain("Mic off");
  expect(
    companionStatus({
      ...ready,
      capturing: true,
      state: "speaking",
      outputMuted: true,
    }),
  ).toBe("Speaking · Output muted");
  expect(
    companionStatus({ ...ready, capturing: true, state: "processing" }),
  ).toBe("Thinking");
  expect(companionStatus({ ...ready, capturing: true })).toBe("Listening");
});

it("lets active Live media state take precedence over Pipeline WS state", () => {
  expect(companionStatus({ ...ready, realtime: "listening", state: "processing" })).toBe("Listening");
  expect(companionStatus({ ...ready, realtime: "speaking", state: "processing" })).toBe("Speaking");
  expect(companionStatus({ ...ready, realtime: "standby", state: "speaking" })).toMatch(/^Standby/);
  expect(companionStatus({ ...ready, realtime: "playback", state: "processing" })).toBe("Live reply · Mic off");
});

it("keeps the idle header brief and advertises RTC speech only once capture has started", () => {
  expect(companionStatus(ready)).toBe("Idle");
  expect(companionStatus({ ...ready, outputMuted: true })).toBe("Idle");
  expect(companionStatus({ ...ready, realtime: "connecting" })).toBe("");
  expect(companionStatus({ ...ready, realtime: "connecting", outputMuted: true })).toBe("");
  expect(companionStatus({ ...ready, realtime: "mic-permission" })).toBe("");
  expect(companionStatus({ ...ready, realtime: "connecting", receiveOnly: true })).toBe("Preparing reply · Mic off");
  expect(companionStatus({ ...ready, realtime: "connecting", capturing: true })).toBe("You can start speaking");
});
