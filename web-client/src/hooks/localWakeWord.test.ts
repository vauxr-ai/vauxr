import { defaultWakePhrase, installWakePack, loadWakePhrase, localWakeWord, normalizeWakePhrase, saveWakePhrase, WakePackNeeded } from "./localWakeWord";

function setup(availability = "available", brand = "Google Chrome", phrase = defaultWakePhrase) {
  const available = vi.fn(async () => availability);
  const install = vi.fn(async () => true);
  const start = vi.fn();
  const abort = vi.fn();
  class Recognition extends EventTarget {
    static available = available;
    processLocally = false;
    start = () => {
      start(this.processLocally);
      this.dispatchEvent(new Event("start"));
    };
    abort = abort;
  }
  const instance = new Recognition();
  vi.stubGlobal("SpeechRecognition", Object.assign(vi.fn(function () { return instance; }), { available, install }));
  Object.defineProperty(navigator, "userAgentData", { configurable: true, value: { brands: [{ brand }] } });
  const controller = new AbortController();
  const onWake = vi.fn();
  const onError = vi.fn();
  const arm = () => localWakeWord(() => phrase).start({ signal: controller.signal, onWake, onError });
  const result = (transcript: string, isFinal = true) => instance.dispatchEvent(
    Object.assign(new Event("result"), { resultIndex: 0, results: [{ isFinal, 0: { transcript } }] }),
  );
  return { arm, controller, onWake, onError, available, install, start, abort, instance, result };
}
afterEach(() => {
  vi.unstubAllGlobals();
  Reflect.deleteProperty(navigator, "userAgentData");
});

it("does not probe Chromium derivatives exposing a nonfunctional local backend", async () => {
  const t = setup("available", "Chromium");
  await expect(t.arm()).rejects.toThrow("not supported");
  expect(t.available).not.toHaveBeenCalled();
});
it.each(["downloadable", "downloading"])("reports %s without installing or starting", async (state) => {
  const t = setup(state);
  await expect(t.arm()).rejects.toBeInstanceOf(WakePackNeeded);
  expect(t.install).not.toHaveBeenCalled();
  expect(t.available).toHaveBeenCalledWith({ langs: ["en-US"], processLocally: true });
  expect(t.start).not.toHaveBeenCalled();
  const result = installWakePack();
  expect(t.install).toHaveBeenCalledExactlyOnceWith({ langs: ["en-US"], processLocally: true });
  await expect(result).resolves.toEqual({ installed: true, outcome: "install() returned true" });
});
it("sets local-only recognition, matches the final phrase at token boundaries and ignores events after abort", async () => {
  const t = setup();
  await t.arm();
  expect(t.start).toHaveBeenCalledWith(true);
  t.result("hey vauxr", false);
  t.result("I said Hey Vauxr");
  expect(t.onWake).not.toHaveBeenCalled();
  t.result("Hey Vauxrish");
  t.result("Hey Vauxr2");
  expect(t.onWake).not.toHaveBeenCalled();
  t.result("Hey, Vauxr. What time is it?");
  expect(t.onWake).toHaveBeenCalledOnce();
  t.controller.abort();
  expect(t.abort).toHaveBeenCalledOnce();
  t.result("hey vauxr");
  t.instance.dispatchEvent(new Event("end"));
  expect(t.start).toHaveBeenCalledOnce();
  expect(t.onWake).toHaveBeenCalledOnce();
});


it("supports a custom phrase and validates persisted preferences", async () => {
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key),
    setItem: (key: string, value: string) => store.set(key, value),
  });
  expect(loadWakePhrase()).toBe(defaultWakePhrase);
  expect(normalizeWakePhrase("  Hello   Computer ")).toBe("Hello Computer");
  expect(normalizeWakePhrase("hello 42")).toBeUndefined();
  expect(normalizeWakePhrase("x".repeat(65))).toBeUndefined();
  saveWakePhrase("Hello Computer");
  const t = setup("available", "Google Chrome", loadWakePhrase());
  await t.arm();
  t.result("hey vauxr");
  expect(t.onWake).not.toHaveBeenCalled();
  t.result("HELLO COMPUTER time please");
  expect(t.onWake).toHaveBeenCalledOnce();
});

it("does not start if eligibility was aborted while Chrome checked availability", async () => {
  const t = setup();
  const arm = t.arm();
  t.controller.abort();
  await arm;
  expect(t.start).not.toHaveBeenCalled();
  expect(t.install).not.toHaveBeenCalled();
});


it.each(["available", "downloadable"])("rechecks availability after false: %s", async availability => {
  const t = setup(availability);
  t.install.mockResolvedValueOnce(false);
  await expect(installWakePack()).resolves.toEqual({
    installed: availability === "available",
    outcome: `install() returned false; availability: ${availability}`,
  });
  expect(t.available).toHaveBeenCalledExactlyOnceWith({ langs: ["en-US"], processLocally: true });
});

it("preserves the actual installation rejection", async () => {
  const t = setup();
  const error = new DOMException("Installation blocked", "NotAllowedError");
  t.install.mockRejectedValueOnce(error);
  await expect(installWakePack()).rejects.toBe(error);
  expect(t.available).not.toHaveBeenCalled();
});
