import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, setCsrf } from "./api";
import { browserIdentity, readIdentity, saveIdentity, type BrowserIdentity } from "./browser";

function makeInMemoryIndexedDB() {
  const store = new Map<string, unknown>();
  const makeRequest = <T,>(run: () => T) => {
    const req: Record<string, unknown> = {};
    queueMicrotask(() => {
      try {
        req.result = run();
        (req.onsuccess as (() => void) | undefined)?.();
      } catch (err) {
        req.error = err;
        (req.onerror as (() => void) | undefined)?.();
      }
    });
    return req;
  };
  const db = {
    createObjectStore: vi.fn(),
    close: vi.fn(),
    transaction: (_name: string, _mode?: string) => {
      const tx: Record<string, unknown> = {
        objectStore: () => ({
          get: (key: string) => makeRequest(() => store.get(key)),
          put: (value: unknown, key: string) => {
            store.set(key, value);
            queueMicrotask(() => (tx.oncomplete as (() => void) | undefined)?.());
          },
          delete: (key: string) => {
            store.delete(key);
            queueMicrotask(() => (tx.oncomplete as (() => void) | undefined)?.());
          },
        }),
      };
      return tx;
    },
  };
  return {
    store,
    indexedDB: {
      open: () => makeRequest(() => db),
    },
  };
}

function makeFakeCrypto() {
  let keyCounter = 0;
  return {
    getRandomValues: (arr: Uint8Array) => {
      for (let i = 0; i < arr.length; i++) arr[i] = (i + 1) & 0xff;
      return arr;
    },
    subtle: {
      generateKey: vi.fn(async () => {
        const id = ++keyCounter;
        return {
          privateKey: { type: "private", extractable: false, _id: id } as unknown as CryptoKey,
          publicKey: { type: "public", extractable: true, _id: id } as unknown as CryptoKey,
        };
      }),
      exportKey: vi.fn(async (_fmt: string, key: { _id?: number }) => {
        const bytes = new Uint8Array(32).fill(key._id ?? 1);
        return bytes.buffer;
      }),
      digest: vi.fn(async (_alg: string, data: ArrayBuffer) => {
        const first = new Uint8Array(data)[0] ?? 1;
        return new Uint8Array(32).fill(first + 10).buffer;
      }),
      sign: vi.fn(async () => new Uint8Array(64).fill(0xab).buffer),
    },
  };
}

const VALID_TOKEN = "vx_dev_" + "A".repeat(43);
const OLD_TOKEN = "vx_dev_" + "Z".repeat(43);
const SERVER_ID_1 = "1".repeat(32);
const SERVER_ID_2 = "2".repeat(32);
const REQUEST_ID = "a".repeat(32);
const NONCE = "b".repeat(64);
const OWNER_GEN = "c".repeat(32);
const OP_ID = "d".repeat(32);

function jsonRes(body: object, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("browserIdentity automatic re-enrollment", () => {
  let idb: ReturnType<typeof makeInMemoryIndexedDB>;

  beforeEach(() => {
    idb = makeInMemoryIndexedDB();
    vi.stubGlobal("indexedDB", idb.indexedDB);
    vi.stubGlobal("crypto", makeFakeCrypto());
    const sessionMap = new Map<string, string>();
    vi.stubGlobal("sessionStorage", {
      getItem: (k: string) => sessionMap.get(k) ?? null,
      setItem: (k: string, v: string) => sessionMap.set(k, v),
      removeItem: (k: string) => sessionMap.delete(k),
      clear: () => sessionMap.clear(),
    });
    setCsrf("secret-csrf-token");
  });

  afterEach(() => {
    setCsrf("");
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function makeEnrollmentMock(options: {
    pollStatus?: number;
    recoverStatus?: number;
    recoverCode?: string;
    serverId?: string;
    deviceIdOverride?: string;
  } = {}) {
    const calls: string[] = [];
    const serverId = options.serverId ?? SERVER_ID_1;
    let lastRequestedPubKey = "";
    const fetcher = vi.fn(async (path: string, init?: RequestInit) => {
      calls.push(path);
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      if (path === "/api/lifecycle/v1/poll") {
        if (options.pollStatus && options.pollStatus !== 200) {
          return jsonRes({ error: "unauthorized" }, options.pollStatus);
        }
        return jsonRes({ version: 1, state: "idle" });
      }
      if (path === "/api/lifecycle/v1/recover") {
        if (options.recoverStatus && options.recoverStatus !== 200) {
          return jsonRes(
            { error: options.recoverCode ?? (options.recoverStatus === 404 ? "not_found" : "unauthorized") },
            options.recoverStatus,
          );
        }
        return jsonRes({ version: 1, state: "queued" });
      }
      if (path === "/api/enrollment/v1/request") {
        lastRequestedPubKey = body.public_key;
        const deviceId = options.deviceIdOverride ?? `dev_${lastRequestedPubKey.slice(0, 16)}`;
        return jsonRes({
          version: 1,
          request_id: REQUEST_ID,
          server_id: serverId,
          origin: location.origin,
          kind: "browser",
          public_key: lastRequestedPubKey,
          device_id: deviceId,
          nonce: NONCE,
          expires_at: Math.floor(Date.now() / 1000) + 300,
          owner_generation: OWNER_GEN,
          display_name: "Browser voice",
        });
      }
      if (path === "/api/enrollment/v1/prove") return jsonRes({ code: "1234" });
      if (path === "/api/enrollment/v1/initiate") return jsonRes({ ok: true });
      if (path === "/api/enrollment/v1/approve") return jsonRes({ ok: true });
      if (path === "/api/enrollment/v1/redeem") {
        const deviceId = options.deviceIdOverride ?? `dev_${lastRequestedPubKey.slice(0, 16)}`;
        return jsonRes({
          device_id: deviceId,
          device_token: VALID_TOKEN,
          operation_id: OP_ID,
        });
      }
      if (path === "/api/lifecycle/v1/ack") return jsonRes({ version: 1, state: "acknowledged" });
      return jsonRes({}, 404);
    });
    vi.stubGlobal("fetch", fetcher);
    return { fetcher, calls };
  }

  it("automatically re-enrolls a retired browser identity (e.g. after logout)", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const retired: BrowserIdentity = {
      privateKey: { type: "private", extractable: false } as CryptoKey,
      publicKey: "11".repeat(32),
      deviceId: "dev_existing_browser",
      origin: location.origin,
      serverId: SERVER_ID_1,
      enrolled: true,
      token: undefined,
    };
    await saveIdentity(retired);
    const { calls } = makeEnrollmentMock({
      serverId: SERVER_ID_1,
      deviceIdOverride: "dev_existing_browser",
    });

    const result = await browserIdentity(false);
    expect(result.deviceId).toBe("dev_existing_browser");
    expect(result.token).toBe(VALID_TOKEN);
    expect(calls).toContain("/api/lifecycle/v1/recover");
    expect(calls).toContain("/api/enrollment/v1/request");
    expect(warn).toHaveBeenCalledWith(
      expect.stringContaining("[vauxr] Browser device identity was retired; re-enrolling automatically..."),
    );
    const allLogs = warn.mock.calls.flat().join(" ");
    expect(allLogs).not.toContain(VALID_TOKEN);
    expect(allLogs).not.toContain("secret-csrf-token");
  });

  it("automatically re-enrolls when stored device token is revoked on server (poll 401)", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const revoked: BrowserIdentity = {
      privateKey: { type: "private", extractable: false } as CryptoKey,
      publicKey: "11".repeat(32),
      deviceId: "dev_revoked_browser",
      origin: location.origin,
      serverId: SERVER_ID_1,
      enrolled: true,
      token: OLD_TOKEN,
    };
    await saveIdentity(revoked);
    const { calls } = makeEnrollmentMock({
      pollStatus: 401,
      serverId: SERVER_ID_1,
      deviceIdOverride: "dev_revoked_browser",
    });

    const result = await browserIdentity(false);
    expect(result.deviceId).toBe("dev_revoked_browser");
    expect(result.token).toBe(VALID_TOKEN);
    expect(calls[0]).toBe("/api/lifecycle/v1/poll");
    expect(calls).toContain("/api/lifecycle/v1/recover");
    expect(calls).toContain("/api/enrollment/v1/redeem");
    const allLogs = warn.mock.calls.flat().join(" ");
    expect(allLogs).toContain("[vauxr] Browser device identity was retired");
    expect(allLogs).not.toContain(OLD_TOKEN);
    expect(allLogs).not.toContain(VALID_TOKEN);
  });

  it("clears stale local identity, removes the orphaned recover op, and enrolls fresh when server data was wiped (recover 404)", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const events = vi.fn();
    window.addEventListener("lifecycle-operation", events);
    const existingOp = {
      operation_id: "existing-op-1",
      role: "device",
      subject: "other-device",
      action: "rotate",
      state: "queued",
    };
    sessionStorage.setItem("vauxr-operations", JSON.stringify([existingOp]));
    try {
      const stale: BrowserIdentity = {
        privateKey: { type: "private", extractable: false } as CryptoKey,
        publicKey: "11".repeat(32),
        deviceId: "dev_stale_from_old_server",
        origin: location.origin,
        serverId: SERVER_ID_1,
        enrolled: true,
        token: OLD_TOKEN,
      };
      await saveIdentity(stale);
      const { calls } = makeEnrollmentMock({
        pollStatus: 401,
        recoverStatus: 404,
        recoverCode: "not_found",
        serverId: SERVER_ID_2,
      });

      const result = await browserIdentity(false);
      expect(result.deviceId).not.toBe("dev_stale_from_old_server");
      expect(result.serverId).toBe(SERVER_ID_2);
      expect(result.token).toBe(VALID_TOKEN);
      expect(calls).toContain("/api/lifecycle/v1/recover");
      expect(calls).toContain("/api/enrollment/v1/request");
      expect(warn).toHaveBeenCalledWith(
        expect.stringContaining("[vauxr] Stored browser device identity is unknown on this server"),
      );
      // Dead 404 recover operation was removed while unrelated retained ops stay intact.
      expect(JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]")).toEqual([existingOp]);
      expect(events).toHaveBeenCalledTimes(2);
    } finally {
      window.removeEventListener("lifecycle-operation", events);
    }
  });

  it("preserves owner authority boundary when owner session is unauthenticated (recover 401)", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const expired = vi.fn();
    window.addEventListener("owner-expired", expired);
    try {
      const retired: BrowserIdentity = {
        privateKey: { type: "private", extractable: false } as CryptoKey,
        publicKey: "11".repeat(32),
        deviceId: "dev_existing_browser",
        origin: location.origin,
        serverId: SERVER_ID_1,
        enrolled: true,
        token: undefined,
      };
      await saveIdentity(retired);
      const { calls } = makeEnrollmentMock({
        recoverStatus: 401,
        recoverCode: "unauthorized",
      });

      await expect(browserIdentity(false)).rejects.toBeInstanceOf(ApiError);
      expect(calls).toEqual(["/api/lifecycle/v1/recover"]);
      expect(expired).toHaveBeenCalledTimes(1);
      // Stale identity was NOT cleared when owner auth failed.
      const stillStored = await readIdentity();
      expect(stillStored?.deviceId).toBe("dev_existing_browser");
    } finally {
      window.removeEventListener("owner-expired", expired);
    }
  });
});
