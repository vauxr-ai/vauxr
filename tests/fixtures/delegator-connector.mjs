// Run the installed connector and SDK against disposable state. Only the host
// model dispatch is doubled: it inspects the session it would run against.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { resolve, join } from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const [plugin, root] = process.argv.slice(2).map(path => resolve(path));
const require = createRequire(join(plugin, "package.json"));
const load = path => import(pathToFileURL(path).href);
const { VauxrBridge } = await load(join(plugin, "dist/src/bridge.js"));
const { RealtimeConversations } = await load(join(plugin, "dist/src/realtime.js"));
const sdk = name => load(require.resolve("openclaw/plugin-sdk/" + name));
const { getSessionEntry } = await sdk("session-store-runtime");
const { readVisibleSessionTranscriptMessageEntries, appendSessionTranscriptMessagesByIdentity } =
  await sdk("session-transcript-runtime");

const agentId = "kitchen";
const storePath = join(root, "sessions.json");
const config = { session: { store: storePath }, agents: { list: [{ id: agentId, workspace: root, default: true }] } };
const send = message => process.stdout.write(JSON.stringify(message) + "\n");
const bootstrap = RealtimeConversations.prototype.bootstrap;
RealtimeConversations.prototype.bootstrap = async function (...args) {
  try { return await bootstrap.apply(this, args); }
  catch (error) { console.error(error); throw error; }
};
const record = RealtimeConversations.prototype.record;
let unblock;
let emitAgentEvent;
let droppedReceipt = false;
RealtimeConversations.prototype.record = async function (deviceId, session, fragments, title) {
  const delayed = deviceId === "dev-1" && fragments.some(fragment => fragment.text === "We’re visiting Japan.");
  if (delayed && !droppedReceipt) {
    await new Promise(resolve => {
      unblock = resolve;
      send({ event: "record-waiting" });
    });
    await record.call(this, deviceId, session, fragments, title);
    droppedReceipt = true;
    throw new Error("Simulated lost receipt after durable append");
  }
  const result = await record.call(this, deviceId, session, fragments, title);
  if (deviceId === "dev-1" && fragments.some(fragment => fragment.text === "Checking now.")) {
    const history = await readVisibleSessionTranscriptMessageEntries(this.scope(deviceId, session));
    send({ event: "finished", messages: history.map(({ message }) => [message.role, message.content[0].text]) });
  }
  return result;
};

const bridge = new VauxrBridge({
  config,
  logger: { debug() {}, info() {}, warn() {}, error() {} },
  runtime: { events: { onAgentEvent(callback) { emitAgentEvent = callback; } }, channel: {
    session: { resolveStorePath: () => storePath, recordInboundSession() {} },
    inbound: { async run({ adapter }) {
      const turn = adapter.resolveTurn();
      assert.equal(turn.routeSessionKey, "agent:kitchen:vauxr:dev-1");
      assert.equal(turn.storePath, storePath);
      await turn.runDispatch();
    } },
    reply: {
      withReplyDispatcher: ({ run }) => run(),
      createReplyDispatcherWithTyping: () => ({ dispatcher: {} }),
      async dispatchReplyFromConfig({ ctx, replyOptions }) {
        assert.equal(ctx.BodyForAgent, "check the weather there");
        assert.equal(replyOptions.suppressNextUserMessagePersistence, undefined);
        const target = { agentId, storePath, sessionKey: ctx.SessionKey };
        const scope = { ...target, sessionId: getSessionEntry(target).sessionId };
        const history = await readVisibleSessionTranscriptMessageEntries(scope);
        send({ event: "inference", input: [
          ...history.map(({ message }) => [message.role, message.content[0].text]),
          ["user", ctx.BodyForAgent],
        ] });
        // Stand in for the host dispatch's normal persistence and response, not
        // the bridge's record path. The consultant owns this one user message.
        await appendSessionTranscriptMessagesByIdentity({
          ...scope, config, messages: [{ eventId: "test-consult-user", message: {
            role: "user", content: [{ type: "text", text: ctx.BodyForAgent }], timestamp: Date.now(),
          } }],
        });
        replyOptions.onAgentRunStart("test-consult");
        emitAgentEvent({ runId: "test-consult", stream: "lifecycle", data: { phase: "end", yielded: true } });
      },
    },
  } },
}, { url: "ws://127.0.0.1:8765" });
bridge.subscribeAgentEvents();
bridge.authenticated = true;
bridge.ws = { readyState: 1, send(raw) { send(JSON.parse(raw)); } };

for await (const line of createInterface({ input: process.stdin })) {
  const message = JSON.parse(line);
  if (message.unblock) {
    unblock();
  } else {
    void bridge.handleRealtime(message);
  }
}
