import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  DEVICE_REVOKED_CLOSE_CODE,
  EnrollmentError,
  VauxrClient,
  buildEnrollmentTranscript,
  bytesToHex,
  createBrowserCredentialStore,
  createMemoryCredentialStore,
  createRevocationHandler,
  createSocket,
  enrollDevice,
  generateDeviceKeyPair,
  handleDeviceRevocation,
  isRevocationCloseCode,
  signEnrollmentTranscript,
  validateEnrollmentChallenge,
} from "@vauxr/sdk";
import { enrollDevice as enrollDeviceSubpath } from "@vauxr/sdk/enrollment";

const VECTOR_URL = new URL("../../../tests/fixtures/enrollment-v1-vector.json", import.meta.url);
const VECTOR = JSON.parse(readFileSync(VECTOR_URL, "utf8"));

const VALID_TOKEN = "vx_dev_" + "A".repeat(43);
const FRESH_TOKEN = "vx_dev_" + "B".repeat(43);
const SERVER_ID = "1".repeat(32);
const REQUEST_ID = "a".repeat(32);
const NONCE = "b".repeat(64);
const OWNER_GEN = "c".repeat(32);
const OP_ID = "d".repeat(32);

function hexToBytes(hex) {
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < bytes.length; i++) {
    bytes[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  }
  return bytes;
}

function makeChallenge(overrides = {}) {
  return {
    version: 1,
    request_id: REQUEST_ID,
    server_id: SERVER_ID,
    origin: "https://vauxr.example",
    kind: "physical",
    public_key: "0".repeat(64),
    device_id: "dev_test_device",
    nonce: NONCE,
    expires_at: Math.floor(Date.now() / 1000) + 300,
    owner_generation: OWNER_GEN,
    display_name: "CLI App",
    ...overrides,
  };
}

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function verifySignature(publicKeyHex, action, challenge, signatureHex) {
  const pubKey = await crypto.subtle.importKey(
    "raw",
    hexToBytes(publicKeyHex),
    "Ed25519",
    false,
    ["verify"],
  );
  const msg = new TextEncoder().encode(buildEnrollmentTranscript(action, challenge));
  return crypto.subtle.verify("Ed25519", pubKey, hexToBytes(signatureHex), msg);
}

test("subpath @vauxr/sdk/enrollment exports enrollDevice", () => {
  assert.equal(enrollDeviceSubpath, enrollDevice);
});

test("matches tests/fixtures/enrollment-v1-vector.json transcript and Ed25519 signature byte-for-byte", async () => {
  const message = buildEnrollmentTranscript(VECTOR.action, VECTOR.challenge);
  assert.equal(message, VECTOR.message_ascii);

  // Wrap RFC 8032 32-byte Ed25519 seed in PKCS#8 DER header (RFC 8410).
  const pkcs8Header = hexToBytes("302e020100300506032b657004220420");
  const seed = hexToBytes(VECTOR.seed_hex);
  const pkcs8 = new Uint8Array(pkcs8Header.length + seed.length);
  pkcs8.set(pkcs8Header, 0);
  pkcs8.set(seed, pkcs8Header.length);

  const privateKey = await crypto.subtle.importKey(
    "pkcs8",
    pkcs8,
    "Ed25519",
    false,
    ["sign"],
  );

  const signature = await signEnrollmentTranscript(
    privateKey,
    VECTOR.action,
    VECTOR.challenge,
  );
  assert.equal(signature, VECTOR.signature_hex);

  const verified = await verifySignature(
    VECTOR.challenge.public_key,
    VECTOR.action,
    VECTOR.challenge,
    signature,
  );
  assert.equal(verified, true);
});

test("generateDeviceKeyPair produces valid Ed25519 key pair and SHA-256 deviceId in Node", async () => {
  const pair = await generateDeviceKeyPair();
  assert.match(pair.publicKey, /^[a-f0-9]{64}$/);
  assert.match(pair.deviceId, /^dev_[a-f0-9]{64}$/);
  const challenge = makeChallenge({ public_key: pair.publicKey, device_id: pair.deviceId });
  const sig = await signEnrollmentTranscript(pair.privateKey, "prove", challenge);
  assert.match(sig, /^[a-f0-9]{128}$/);
  assert.equal(await verifySignature(pair.publicKey, "prove", challenge, sig), true);
  assert.equal(bytesToHex(new Uint8Array([0, 15, 255])), "000fff");
});

test("validateEnrollmentChallenge rejects mismatched binding fields and expired challenges", () => {
  const base = makeChallenge();
  const expected = {
    origin: base.origin,
    kind: "physical",
    publicKey: base.public_key,
    displayName: base.display_name,
    nowMs: (base.expires_at - 60) * 1000,
  };
  assert.equal(validateEnrollmentChallenge(base, expected).request_id, base.request_id);

  assert.throws(
    () => validateEnrollmentChallenge({ ...base, origin: "https://evil.example" }, expected),
    (err) => err instanceof EnrollmentError && err.code === "binding_mismatch",
  );
  assert.throws(
    () => validateEnrollmentChallenge({ ...base, expires_at: base.expires_at - 120 }, expected),
    (err) => err instanceof EnrollmentError && err.code === "binding_mismatch",
  );
  assert.throws(
    () => validateEnrollmentChallenge(base, { ...expected, serverId: "9".repeat(32) }),
    (err) => err instanceof EnrollmentError && err.code === "binding_mismatch",
  );
});

test("out-of-band flow: request -> prove -> onApprovalRequired -> poll /status -> redeem", async () => {
  const store = createMemoryCredentialStore();
  const calls = [];
  const prompts = [];
  const statuses = ["ready", "initiated", "approved"];
  let challenge;

  const mockFetch = async (url, init) => {
    const pathname = new URL(url).pathname;
    const body = JSON.parse(String(init.body));
    calls.push({ pathname, body, credentials: init.credentials });

    if (pathname === "/api/enrollment/v1/request") {
      challenge = makeChallenge({
        public_key: body.public_key,
        display_name: body.display_name,
        kind: body.kind,
        device_id: `dev_${body.public_key.slice(0, 16)}`,
      });
      return jsonResponse(challenge);
    }
    if (pathname === "/api/enrollment/v1/prove") {
      const ok = await verifySignature(challenge.public_key, "prove", challenge, body.signature);
      assert.equal(ok, true, "prove signature must verify");
      return jsonResponse({ version: 1, status: "ready", code: "4829", expires_at: challenge.expires_at });
    }
    if (pathname === "/api/enrollment/v1/status") {
      const ok = await verifySignature(challenge.public_key, "status", challenge, body.signature);
      assert.equal(ok, true, "status signature must verify");
      const nextStatus = statuses.shift() ?? "approved";
      return jsonResponse({
        request_id: challenge.request_id,
        device_id: challenge.device_id,
        kind: challenge.kind,
        display_name: challenge.display_name,
        status: nextStatus,
        expires_at: challenge.expires_at,
      });
    }
    if (pathname === "/api/enrollment/v1/redeem") {
      const ok = await verifySignature(challenge.public_key, "redeem", challenge, body.signature);
      assert.equal(ok, true, "redeem signature must verify");
      return jsonResponse({
        version: 1,
        status: "consumed",
        device_id: challenge.device_id,
        device_token: VALID_TOKEN,
      });
    }
    return jsonResponse({ error: "not_found" }, 404);
  };

  const identity = await enrollDevice({
    baseUrl: "https://vauxr.example",
    displayName: "CLI App",
    store,
    fetch: mockFetch,
    pollIntervalMs: 5,
    onApprovalRequired: (prompt) => {
      prompts.push(prompt);
    },
  });

  assert.equal(identity.token, VALID_TOKEN);
  assert.equal(identity.pendingRedemption, undefined);
  assert.equal(identity.enrolled, true);
  assert.equal(prompts.length, 1);
  assert.equal(prompts[0].userCode, "4829");
  assert.equal(prompts[0].verificationUrl, "https://vauxr.example/");
  assert.equal(prompts[0].requestId, REQUEST_ID);
  assert.deepEqual(
    calls.map((c) => c.pathname),
    [
      "/api/enrollment/v1/request",
      "/api/enrollment/v1/prove",
      "/api/enrollment/v1/status",
      "/api/enrollment/v1/status",
      "/api/enrollment/v1/status",
      "/api/enrollment/v1/redeem",
    ],
  );
  const persisted = await store.get();
  assert.equal(persisted?.token, VALID_TOKEN);
  assert.equal(persisted?.pendingRedemption, undefined);
});

test("out-of-band flow handles denied, expired, and aborted polling cleanly", async () => {
  for (const terminalStatus of ["denied", "expired"]) {
    const store = createMemoryCredentialStore();
    let challenge;
    const post = async (path, body) => {
      if (path === "/api/enrollment/v1/request") {
        challenge = makeChallenge({ public_key: body.public_key, display_name: body.display_name });
        return challenge;
      }
      if (path === "/api/enrollment/v1/prove") return { code: "1111", expires_at: challenge.expires_at };
      if (path === "/api/enrollment/v1/status") {
        return {
          request_id: challenge.request_id,
          device_id: challenge.device_id,
          kind: challenge.kind,
          display_name: challenge.display_name,
          status: terminalStatus,
          expires_at: challenge.expires_at,
        };
      }
      throw new Error(`unexpected path ${path}`);
    };

    await assert.rejects(
      () =>
        enrollDevice({
          origin: "https://vauxr.example",
          displayName: "CLI App",
          store,
          post,
          pollIntervalMs: 5,
        }),
      (err) => err instanceof EnrollmentError && err.code === terminalStatus,
    );
    const saved = await store.get();
    assert.equal(saved?.pendingRedemption, undefined);
  }

  // Abort during polling sleep
  const controller = new AbortController();
  const store = createMemoryCredentialStore();
  let challenge;
  const post = async (path, body) => {
    if (path === "/api/enrollment/v1/request") {
      challenge = makeChallenge({ public_key: body.public_key, display_name: body.display_name });
      return challenge;
    }
    if (path === "/api/enrollment/v1/prove") return { code: "2222", expires_at: challenge.expires_at };
    if (path === "/api/enrollment/v1/status") {
      setTimeout(() => controller.abort(new Error("user cancelled")), 10);
      return {
        request_id: challenge.request_id,
        device_id: challenge.device_id,
        kind: challenge.kind,
        display_name: challenge.display_name,
        status: "ready",
        expires_at: challenge.expires_at,
      };
    }
    throw new Error(`unexpected path ${path}`);
  };

  await assert.rejects(
    () =>
      enrollDevice({
        origin: "https://vauxr.example",
        displayName: "CLI App",
        store,
        post,
        pollIntervalMs: 10_000,
        signal: controller.signal,
      }),
    (err) => err instanceof EnrollmentError && err.code === "aborted",
  );
});

test("owner-session flow auto-approves via initiate -> approve -> redeem and calls onAcknowledge", async () => {
  const store = createMemoryCredentialStore();
  const calls = [];
  let acknowledgedOpId;
  let challenge;

  const post = async (path, body) => {
    calls.push({ path, body });
    if (path === "/api/enrollment/v1/request") {
      challenge = makeChallenge({
        kind: "browser",
        public_key: body.public_key,
        display_name: body.display_name,
        device_id: `dev_${body.public_key.slice(0, 16)}`,
      });
      return challenge;
    }
    if (path === "/api/enrollment/v1/prove") return { code: "7777", expires_at: challenge.expires_at };
    if (path === "/api/enrollment/v1/initiate") {
      assert.equal(body.code, "7777");
      return { ok: true };
    }
    if (path === "/api/enrollment/v1/approve") {
      assert.equal(body.code, "7777");
      return { ok: true };
    }
    if (path === "/api/enrollment/v1/redeem") {
      return {
        device_id: challenge.device_id,
        device_token: VALID_TOKEN,
        operation_id: OP_ID,
      };
    }
    throw new Error(`unexpected path ${path}`);
  };

  const identity = await enrollDevice({
    mode: "owner-session",
    origin: "https://vauxr.example",
    displayName: "Browser voice",
    store,
    post,
    onAcknowledge: async (id) => {
      acknowledgedOpId = id.operationId;
      id.operationId = undefined;
      await store.set(id);
    },
  });

  assert.equal(identity.token, VALID_TOKEN);
  assert.equal(acknowledgedOpId, OP_ID);
  assert.equal(identity.operationId, undefined);
  assert.deepEqual(
    calls.map((c) => c.path),
    [
      "/api/enrollment/v1/request",
      "/api/enrollment/v1/prove",
      "/api/enrollment/v1/initiate",
      "/api/enrollment/v1/approve",
      "/api/enrollment/v1/redeem",
    ],
  );
});

test("pending-redemption recovery redeems an already-approved pending request without re-requesting", async () => {
  const pair = await generateDeviceKeyPair();
  const pendingChallenge = makeChallenge({
    public_key: pair.publicKey,
    device_id: pair.deviceId,
  });
  const store = createMemoryCredentialStore({
    privateKey: pair.privateKey,
    publicKey: pair.publicKey,
    deviceId: pair.deviceId,
    origin: "https://vauxr.example",
    serverId: SERVER_ID,
    enrolled: true,
    pendingRedemption: pendingChallenge,
  });

  const calls = [];
  const post = async (path) => {
    calls.push(path);
    if (path === "/api/enrollment/v1/status") {
      return {
        request_id: pendingChallenge.request_id,
        device_id: pendingChallenge.device_id,
        kind: pendingChallenge.kind,
        display_name: pendingChallenge.display_name,
        status: "approved",
        expires_at: pendingChallenge.expires_at,
      };
    }
    if (path === "/api/enrollment/v1/redeem") {
      return {
        device_id: pair.deviceId,
        device_token: VALID_TOKEN,
      };
    }
    throw new Error(`unexpected path ${path}`);
  };

  const identity = await enrollDevice({
    origin: "https://vauxr.example",
    displayName: "CLI App",
    store,
    post,
  });

  assert.equal(identity.token, VALID_TOKEN);
  assert.equal(identity.pendingRedemption, undefined);
  assert.deepEqual(calls, ["/api/enrollment/v1/status", "/api/enrollment/v1/redeem"]);
});

test("pluggable custom CredentialStore and browser IndexedDB CredentialStore semantics", async () => {
  // Custom async store
  let backing;
  const ops = [];
  const customStore = {
    async get() {
      ops.push("get");
      return backing;
    },
    async set(value) {
      ops.push("set");
      backing = { ...value };
    },
    async clear() {
      ops.push("clear");
      backing = undefined;
    },
  };

  let challenge;
  const post = async (path, body) => {
    if (path === "/api/enrollment/v1/request") {
      challenge = makeChallenge({ public_key: body.public_key, display_name: body.display_name });
      return challenge;
    }
    if (path === "/api/enrollment/v1/prove") return { code: "3333", expires_at: challenge.expires_at };
    if (path === "/api/enrollment/v1/status") {
      return {
        request_id: challenge.request_id,
        device_id: challenge.device_id,
        kind: challenge.kind,
        display_name: challenge.display_name,
        status: "approved",
        expires_at: challenge.expires_at,
      };
    }
    if (path === "/api/enrollment/v1/redeem") {
      return { device_id: challenge.device_id, device_token: VALID_TOKEN };
    }
    throw new Error(`unexpected path ${path}`);
  };

  const enrolled = await enrollDevice({
    origin: "https://vauxr.example",
    displayName: "CLI App",
    store: customStore,
    post,
    pollIntervalMs: 5,
  });
  assert.equal(enrolled.token, VALID_TOKEN);
  assert.equal(backing.token, VALID_TOKEN);
  assert.ok(ops.includes("get") && ops.includes("set"));

  // Browser IndexedDB store with injected mock IDBFactory
  const map = new Map();
  const makeReq = (fn) => {
    const req = {};
    queueMicrotask(() => {
      try {
        req.result = fn();
        req.onsuccess?.();
      } catch (err) {
        req.error = err;
        req.onerror?.();
      }
    });
    return req;
  };
  const mockDb = {
    createObjectStore() {},
    close() {},
    transaction() {
      const tx = {
        objectStore: () => ({
          get: (k) => makeReq(() => map.get(k)),
          put: (v, k) => {
            map.set(k, v);
            queueMicrotask(() => tx.oncomplete?.());
          },
          delete: (k) => {
            map.delete(k);
            queueMicrotask(() => tx.oncomplete?.());
          },
        }),
      };
      return tx;
    },
  };
  const idbStore = createBrowserCredentialStore({
    indexedDB: { open: () => makeReq(() => mockDb) },
  });
  await idbStore.set(enrolled);
  assert.equal((await idbStore.get())?.token, VALID_TOKEN);
  await idbStore.clear();
  assert.equal(await idbStore.get(), undefined);
});

test("WS 4003 revocation fires onRevoked, clears credentials, and supports re-enrollment", async () => {
  assert.equal(DEVICE_REVOKED_CLOSE_CODE, 4003);
  assert.equal(isRevocationCloseCode(4003), true);
  assert.equal(isRevocationCloseCode(1006), false);
  assert.equal(isRevocationCloseCode(undefined), false);

  const pair = await generateDeviceKeyPair();
  const store = createMemoryCredentialStore({
    privateKey: pair.privateKey,
    publicKey: pair.publicKey,
    deviceId: pair.deviceId,
    origin: "https://vauxr.example",
    token: VALID_TOKEN,
    enrolled: true,
  });

  let reenrollPrompted = false;
  const handler = createRevocationHandler({
    store,
    onReenrollRequired: () => {
      reenrollPrompted = true;
    },
  });

  // Non-4003 close code does not clear credentials
  const nonRevoked = await handler({ code: 1006, reason: "network" });
  assert.equal(nonRevoked.revoked, false);
  assert.equal((await store.get())?.token, VALID_TOKEN);

  // Wire into createSocket / VauxrClient and simulate WS close 4003
  const originalWebSocket = globalThis.WebSocket;
  let lastWs;
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    constructor() {
      lastWs = this;
    }
    send() {}
    close() {
      this.readyState = 3;
    }
  };
  try {
    let revokedPromise;
    const socket = createSocket({
      reconnect: true,
      onRevoked: (event) => {
        revokedPromise = handler(event);
      },
      onReady() {},
      onTranscript() {},
      onAudioStart() {},
      onAudioFrame() {},
      onAudioEnd() {},
      onError() {},
    });
    socket.connect("wss://vauxr.example/device", pair.deviceId, VALID_TOKEN);
    lastWs.onclose({ code: 4003, reason: "revoked" });
    const res = await revokedPromise;
    assert.equal(res.revoked, true);
    assert.equal(res.cleared, true);
    assert.equal(reenrollPrompted, true);
    assert.equal(await store.get(), undefined);

    // Also verify VauxrClient forwards onRevoked
    const clientRevoked = [];
    const audio = {
      startCapture: async () => {},
      stopCapture() {},
      stopPlayback() {},
      preparePlayback() {},
      configure() {},
      setOutputVolume() {},
      setMuted() {},
      cue() {},
      setPlaybackRate() {},
      resetPlayback() {},
      queuePlayback() {},
    };
    const client = new VauxrClient({
      audio,
      onRevoked: (ev) => clientRevoked.push(ev),
    });
    client.connect("wss://vauxr.example/device", pair.deviceId, VALID_TOKEN);
    lastWs.onclose({ code: 4003, reason: "owner_revoked" });
    assert.deepEqual(clientRevoked, [{ code: 4003, reason: "owner_revoked" }]);
  } finally {
    globalThis.WebSocket = originalWebSocket;
  }

  // preserveKeyPair clears token/operationId/pendingRedemption while keeping key pair
  await store.set({
    privateKey: pair.privateKey,
    publicKey: pair.publicKey,
    deviceId: pair.deviceId,
    origin: "https://vauxr.example",
    token: VALID_TOKEN,
    operationId: OP_ID,
    pendingRedemption: { request_id: REQUEST_ID },
    enrolled: true,
  });
  await handleDeviceRevocation({ store, preserveKeyPair: true });
  const preserved = await store.get();
  assert.equal(preserved?.deviceId, pair.deviceId);
  assert.equal(preserved?.token, undefined);
  assert.equal(preserved?.operationId, undefined);
  assert.equal(preserved?.pendingRedemption, undefined);

  // Automatic reEnroll on revocation
  let challenge;
  const reenrolled = await handleDeviceRevocation({
    store,
    reEnroll: {
      origin: "https://vauxr.example",
      displayName: "CLI App",
      pollIntervalMs: 5,
      post: async (path, body) => {
        if (path === "/api/enrollment/v1/request") {
          challenge = makeChallenge({ public_key: body.public_key, display_name: body.display_name });
          return challenge;
        }
        if (path === "/api/enrollment/v1/prove") return { code: "9999", expires_at: challenge.expires_at };
        if (path === "/api/enrollment/v1/status") {
          return {
            request_id: challenge.request_id,
            device_id: challenge.device_id,
            kind: challenge.kind,
            display_name: challenge.display_name,
            status: "approved",
            expires_at: challenge.expires_at,
          };
        }
        if (path === "/api/enrollment/v1/redeem") {
          return { device_id: challenge.device_id, device_token: FRESH_TOKEN };
        }
        throw new Error(`unexpected path ${path}`);
      },
    },
  });
  assert.equal(reenrolled.revoked, true);
  assert.equal(reenrolled.identity?.token, FRESH_TOKEN);
});
