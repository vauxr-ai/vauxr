import { afterEach, expect, it, vi } from "vitest";
import { validateVoiceUrl } from "./ConfigPanel";
afterEach(() => vi.unstubAllGlobals());
it("uses exact owner authority and rejects TLS downgrade, other hosts, secrets and query strings", () => {
  vi.stubGlobal("location", {
    protocol: "https:",
    host: "voice.example",
    hostname: "voice.example",
  });
  expect(validateVoiceUrl("wss://voice.example/device")).toBe(
    "wss://voice.example/device",
  );
  for (const url of [
    "ws://voice.example/device",
    "wss://other.example/device",
    "wss://voice.example:8765/device",
    "wss://user:secret@voice.example/device",
    "wss://voice.example/device?token=secret",
    "wss://voice.example/device#secret",
  ])
    expect(() => validateVoiceUrl(url)).toThrow();
});
