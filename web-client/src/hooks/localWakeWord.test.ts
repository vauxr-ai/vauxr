import { localWakeWord } from "./localWakeWord";

function setup(availability = "available", brand = "Google Chrome") {
  const available = vi.fn(async () => availability);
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
  vi.stubGlobal("SpeechRecognition", Object.assign(vi.fn(function () { return instance; }), { available }));
  Object.defineProperty(navigator, "userAgentData", { configurable: true, value: { brands: [{ brand }] } });
  const controller = new AbortController();
  const onWake = vi.fn();
  const onError = vi.fn();
  const arm = () => localWakeWord().start({ signal: controller.signal, onWake, onError });
  const result = (transcript: string, isFinal = true) => instance.dispatchEvent(
    Object.assign(new Event("result"), { resultIndex: 0, results: [{ isFinal, 0: { transcript } }] }),
  );
  return { arm, controller, onWake, onError, available, start, abort, instance, result };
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
it("never starts the recognizer if the on-device pack is unavailable", async () => {
  const t = setup("downloadable");
  await expect(t.arm()).rejects.toThrow("not installed");
  expect(t.available).toHaveBeenCalledWith({ langs: ["en-US"], processLocally: true });
  expect(t.start).not.toHaveBeenCalled();
});
it("sets local-only recognition, accepts the exact final phrase and ignores events after abort", async () => {
  const t = setup();
  await t.arm();
  expect(t.start).toHaveBeenCalledWith(true);
  t.result("hey nova", false);
  t.result("I said Hey Nova");
  expect(t.onWake).not.toHaveBeenCalled();
  t.result("Hey Nova.");
  expect(t.onWake).toHaveBeenCalledOnce();
  t.controller.abort();
  expect(t.abort).toHaveBeenCalledOnce();
  t.result("hey nova");
  t.instance.dispatchEvent(new Event("end"));
  expect(t.start).toHaveBeenCalledOnce();
  expect(t.onWake).toHaveBeenCalledOnce();
});
