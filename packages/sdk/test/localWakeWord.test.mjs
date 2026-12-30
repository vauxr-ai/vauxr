import assert from "node:assert/strict";
import test from "node:test";
import {
  WakePackNeeded,
  defaultWakePhrase,
  installWakePack,
  loadWakePhrase,
  createLocalWakeWord,
  normalizeWakePhrase,
  saveWakePhrase,
  supportsLocalWake,
} from "../dist/index.js";

function withGlobals(overrides, fn) {
  const saved = new Map();
  for (const [key, value] of Object.entries(overrides)) {
    saved.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const restore = () => {
    for (const [key, desc] of saved.entries()) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };
  try {
    const out = fn();
    if (out && typeof out.then === "function") {
      return out.finally(restore);
    }
    restore();
    return out;
  } catch (err) {
    restore();
    throw err;
  }
}

test("normalizeWakePhrase validates phrases and load/saveWakePhrase scopes per agent", () => {
  const store = new Map();
  withGlobals(
    {
      localStorage: {
        getItem: (k) => store.get(k) ?? null,
        setItem: (k, v) => store.set(k, v),
      },
    },
    () => {
      assert.equal(normalizeWakePhrase("  Hello   Computer "), "Hello Computer");
      assert.equal(normalizeWakePhrase("hello 42"), undefined);
      assert.equal(normalizeWakePhrase("x".repeat(65)), undefined);
      assert.equal(loadWakePhrase("workshop"), defaultWakePhrase);
      saveWakePhrase("hello vauxr");
      saveWakePhrase("hello shop", "workshop");
      assert.equal(loadWakePhrase("workshop"), "hello shop");
      assert.equal(loadWakePhrase("household"), "hello vauxr");
      assert.equal(loadWakePhrase(), "hello vauxr");
    },
  );
});

test("createLocalWakeWord checks Chrome availability, matches phrases, and aborts cleanly", async () => {
  const calls = { available: 0, install: 0, start: 0, abort: 0 };
  class FakeRecognition extends EventTarget {
    processLocally = false;
    maxAlternatives = 1;
    start() {
      calls.start++;
      this.dispatchEvent(new Event("start"));
    }
    abort() {
      calls.abort++;
    }
  }
  const instance = new FakeRecognition();
  const SpeechRecognition = function () { return instance; };
  SpeechRecognition.available = async () => {
    calls.available++;
    return "available";
  };
  SpeechRecognition.install = async () => {
    calls.install++;
    return true;
  };

  await withGlobals(
    {
      navigator: { userAgentData: { brands: [{ brand: "Google Chrome" }] } },
      SpeechRecognition,
    },
    async () => {
      assert.equal(supportsLocalWake(), true);
      const controller = new AbortController();
      let wakes = 0;
      const errors = [];
      await createLocalWakeWord(() => defaultWakePhrase).start({
        signal: controller.signal,
        onWake: () => { wakes++; },
        onError: (err) => errors.push(err),
      });
      assert.equal(calls.start, 1);
      assert.equal(instance.processLocally, true);

      const emit = (transcript, isFinal = true) => {
        instance.dispatchEvent(
          Object.assign(new Event("result"), {
            resultIndex: 0,
            results: [Object.assign([{ transcript }], { isFinal })],
          }),
        );
      };
      emit("hey vauxr", false);
      emit("I said hey vauxr");
      assert.equal(wakes, 0);
      emit("Hey, Vauxr. What time is it?");
      assert.equal(wakes, 1);

      controller.abort();
      assert.equal(calls.abort, 1);
      emit("hey vauxr");
      assert.equal(wakes, 1);
      assert.equal(errors.length, 0);

      const installed = await installWakePack();
      assert.deepEqual(installed, { installed: true, outcome: "install() returned true" });
    },
  );
});

test("createLocalWakeWord throws WakePackNeeded when speech pack is downloadable", async () => {
  const SpeechRecognition = function () {};
  SpeechRecognition.available = async () => "downloadable";
  SpeechRecognition.install = async () => true;

  await withGlobals(
    {
      navigator: { userAgentData: { brands: [{ brand: "Google Chrome" }] } },
      SpeechRecognition,
    },
    async () => {
      const controller = new AbortController();
      await assert.rejects(
        () => createLocalWakeWord().start({ signal: controller.signal, onWake: () => {}, onError: () => {} }),
        (err) => err instanceof WakePackNeeded && err.downloading === false,
      );
    },
  );
});
