import { assistantStatus } from "./assistantStatus";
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
    assistantStatus({ ...ready, connected: false, state: "connecting" }),
  ).toBe("Connecting · Mic off");
  expect(assistantStatus({ ...ready, connected: false, enrolling: true })).toBe(
    "Connecting · Mic off",
  );
  expect(
    assistantStatus({ ...ready, state: "connecting", error: "failure" }),
  ).toBe("Connection failed · Mic off");
  expect(assistantStatus({ ...ready, capturing: true, error: "failure" })).toBe(
    "Connection failed · Mic active",
  );
  expect(
    assistantStatus({ ...ready, connected: false, capturing: true }),
  ).not.toContain("Mic off");
  expect(
    assistantStatus({
      ...ready,
      capturing: true,
      state: "speaking",
      outputMuted: true,
    }),
  ).toBe("Speaking · Output muted");
  expect(
    assistantStatus({ ...ready, capturing: true, state: "processing" }),
  ).toBe("Thinking");
  expect(assistantStatus({ ...ready, capturing: true })).toBe("Listening");
});

it("lets active Live media state take precedence over Pipeline WS state", () => {
  expect(assistantStatus({ ...ready, realtime: "listening", state: "processing" })).toBe("Listening");
  expect(assistantStatus({ ...ready, realtime: "speaking", state: "processing" })).toBe("Speaking");
  expect(assistantStatus({ ...ready, realtime: "standby", state: "speaking" })).toMatch(/^Standby/);
  expect(assistantStatus({ ...ready, realtime: "playback", state: "processing" })).toBe("Live reply · Mic off");
});

it("keeps the idle header brief and advertises RTC speech only once capture has started", () => {
  expect(assistantStatus(ready)).toBe("Idle");
  expect(assistantStatus({ ...ready, outputMuted: true })).toBe("Idle");
  expect(assistantStatus({ ...ready, realtime: "connecting" })).toBe("");
  expect(assistantStatus({ ...ready, realtime: "connecting", outputMuted: true })).toBe("");
  expect(assistantStatus({ ...ready, realtime: "mic-permission" })).toBe("");
  expect(assistantStatus({ ...ready, realtime: "connecting", receiveOnly: true })).toBe("Preparing reply · Mic off");
  expect(assistantStatus({ ...ready, realtime: "connecting", capturing: true })).toBe("You can start speaking");
});

it("shows Waking voice engine... while waking and clears once ready", () => {
  expect(assistantStatus({ ...ready, realtime: "connecting", waking: true })).toBe(
    "Waking voice engine...",
  );
  expect(
    assistantStatus({ ...ready, realtime: "connecting", waking: true, outputMuted: true }),
  ).toBe("Waking voice engine... · Output muted");
  expect(assistantStatus({ ...ready, realtime: "listening", waking: false })).toBe(
    "Listening",
  );
  expect(
    assistantStatus({ ...ready, realtime: "connecting", waking: true, error: "failure" }),
  ).toBe("Connection failed · Mic off");
});
