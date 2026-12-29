import assert from "node:assert/strict";
import test from "node:test";
import {
  createIdentifiedHumanTracker,
  parseIdentifiedHumanControl,
} from "../dist/index.js";

const ALEX = {
  id: "hum_1",
  name: "Alex",
  confidence: 0.88,
  sticky: false,
};

const BLAIR = {
  id: "hum_2",
  name: "Blair",
  confidence: 0.79,
  sticky: true,
};

test("parseIdentifiedHumanControl parses human and active_humans", () => {
  assert.deepEqual(parseIdentifiedHumanControl({ type: "other" }), {
    matched: false,
    human: null,
    activeHumans: null,
  });

  const parsed = parseIdentifiedHumanControl({
    type: "human.identified",
    human: ALEX,
    active_humans: [ALEX, BLAIR, "invalid"],
  });
  assert.equal(parsed.matched, true);
  assert.deepEqual(parsed.human, ALEX);
  assert.deepEqual(parsed.activeHumans, [ALEX, BLAIR]);

  const unknown = parseIdentifiedHumanControl({
    type: "human.identified",
    human: "unknown",
  });
  assert.equal(unknown.matched, true);
  assert.equal(unknown.human, null);
  assert.equal(unknown.activeHumans, null);
});

test("createIdentifiedHumanTracker tracks human, activeHumans, subscriptions, and clear", () => {
  const tracker = createIdentifiedHumanTracker();
  const events = [];
  const unsubscribe = tracker.subscribe((state) => events.push(state));

  assert.equal(tracker.handleControl({ type: "transcript" }), false);
  assert.equal(events.length, 0);

  assert.equal(tracker.handleControl({ type: "human.identified", human: ALEX }), true);
  assert.deepEqual(tracker.human, ALEX);
  assert.deepEqual(tracker.activeHumans, [ALEX]);
  assert.equal(events.length, 1);

  tracker.handleControl({
    type: "human.identified",
    human: BLAIR,
    active_humans: [BLAIR, ALEX],
  });
  assert.deepEqual(tracker.human, BLAIR);
  assert.deepEqual(tracker.activeHumans, [BLAIR, ALEX]);

  tracker.handleControl({ type: "human.identified", human: "unknown" });
  assert.equal(tracker.human, null);
  assert.deepEqual(tracker.activeHumans, []);

  tracker.handleControl({ type: "human.identified", human: ALEX });
  tracker.clear();
  assert.equal(tracker.human, null);
  assert.deepEqual(tracker.activeHumans, []);

  // Second clear is a no-op (no duplicate notification).
  const countBefore = events.length;
  tracker.clear();
  assert.equal(events.length, countBefore);

  unsubscribe();
  tracker.handleControl({ type: "human.identified", human: ALEX });
  assert.equal(events.length, countBefore);
});
