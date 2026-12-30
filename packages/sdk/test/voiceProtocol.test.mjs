import assert from "node:assert/strict";
import test from "node:test";
import {
  ABORT_MESSAGE,
  DEFAULT_FOLLOW_UP_WINDOW_MS,
  createFollowUpWindow,
} from "../dist/index.js";

test("voiceProtocol exposes ABORT_MESSAGE and 12s default follow-up window", () => {
  assert.deepEqual(ABORT_MESSAGE, { type: "abort" });
  assert.equal(DEFAULT_FOLLOW_UP_WINDOW_MS, 12_000);
});

test("createFollowUpWindow arms, expires, re-arms, and cancels cleanly", async () => {
  const win = createFollowUpWindow(30);
  assert.equal(win.active, false);

  let expired = 0;
  win.arm(() => { expired++; });
  assert.equal(win.active, true);
  win.cancel();
  assert.equal(win.active, false);

  await new Promise((r) => setTimeout(r, 50));
  assert.equal(expired, 0);

  await new Promise((resolve) => {
    win.arm(() => {
      expired++;
      resolve();
    }, 20);
  });
  assert.equal(expired, 1);
  assert.equal(win.active, false);
});
