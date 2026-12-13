import { ApiError, clientPost, ownerPost, randomId } from "./api";

class DeviceRecoveryRequiredError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DeviceRecoveryRequiredError";
  }
}

export interface BrowserIdentity {
  privateKey: CryptoKey;
  publicKey: string;
  deviceId: string;
  origin: string;
  serverId?: string;
  token?: string;
  operationId?: string;
  enrolled?: boolean;
  pendingRedemption?: Record<string, unknown>;
}
const hex = (value: ArrayBuffer) =>
  Array.from(new Uint8Array(value), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
async function database() {
  return new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open("vauxr-browser-v1", 1);
    request.onupgradeneeded = () =>
      request.result.createObjectStore("identity");
    request.onsuccess = () => resolve(request.result);
    request.onerror = () =>
      reject(new Error("Browser credential storage unavailable."));
  });
}
export async function readIdentity(): Promise<BrowserIdentity | undefined> {
  const db = await database();
  try {
    return await new Promise((resolve, reject) => {
      const request = db
        .transaction("identity")
        .objectStore("identity")
        .get("current");
      request.onsuccess = () => resolve(request.result);
      request.onerror = () =>
        reject(new Error("Cannot read browser identity."));
    });
  } finally {
    db.close();
  }
}
export async function saveIdentity(identity: BrowserIdentity) {
  const db = await database();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction("identity", "readwrite", {
        durability: "strict",
      });
      tx.objectStore("identity").put(identity, "current");
      tx.oncomplete = () => resolve();
      tx.onerror = tx.onabort = () =>
        reject(
          new Error(
            "Cannot durably save browser identity. Re-enrollment may be required.",
          ),
        );
    });
  } finally {
    db.close();
  }
  const saved = await readIdentity();
  if (
    saved?.token !== identity.token ||
    saved?.operationId !== identity.operationId ||
    saved?.deviceId !== identity.deviceId
  )
    throw new Error("Browser credential readback failed.");
}
export async function clearIdentity(): Promise<void> {
  const db = await database();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction("identity", "readwrite", {
        durability: "strict",
      });
      tx.objectStore("identity").delete("current");
      tx.oncomplete = () => resolve();
      tx.onerror = tx.onabort = () =>
        reject(new Error("Cannot clear browser identity."));
    });
  } finally {
    db.close();
  }
}

async function createFreshIdentity(): Promise<BrowserIdentity> {
  const pair = (await crypto.subtle.generateKey("Ed25519", false, [
    "sign",
    "verify",
  ])) as CryptoKeyPair;
  const raw = await crypto.subtle.exportKey("raw", pair.publicKey);
  const identity: BrowserIdentity = {
    privateKey: pair.privateKey,
    publicKey: hex(raw),
    deviceId: `dev_${hex(await crypto.subtle.digest("SHA-256", raw))}`,
    origin: location.origin,
  };
  await saveIdentity(identity);
  return identity;
}

function isRetiredDeviceError(error: unknown): boolean {
  if (error instanceof DeviceRecoveryRequiredError) return true;
  // clientPost uses device bearer auth (credentials: "omit"), so 401/403 reflects
  // a retired/revoked/unknown browser device credential, never owner session expiry.
  return error instanceof ApiError && (error.status === 401 || error.status === 403);
}

export function transcript(action: string, c: Record<string, unknown>) {
  return JSON.stringify([
    "vauxr-enrollment",
    action,
    ...[
      "version",
      "request_id",
      "server_id",
      "origin",
      "kind",
      "public_key",
      "device_id",
      "nonce",
      "expires_at",
      "owner_generation",
      "display_name",
    ].map((k) => c[k]),
  ]);
}
export async function browserIdentity(
  recover = false,
): Promise<BrowserIdentity> {
  let identity = await readIdentity();
  if (!identity) {
    identity = await createFreshIdentity();
  }
  if (identity.origin !== location.origin)
    throw new Error(
      "Browser identity belongs to another origin. Explicit setup required.",
    );

  let needsRecover = recover;

  if (identity.token && !needsRecover) {
    try {
      await maintainIdentity(identity); // Validate and finish a saved ACK before using voice.
      return identity;
    } catch (error) {
      if (!isRetiredDeviceError(error)) throw error;
      const reason =
        error instanceof ApiError
          ? `status=${error.status}${error.code ? ` code=${error.code}` : ""}`
          : error instanceof Error
            ? error.message
            : "device credential rejected";
      console.warn(
        `[vauxr] Browser device identity was retired (${reason}); re-enrolling automatically...`,
      );
      needsRecover = true;
    }
  }

  if (identity.enrolled && !needsRecover && identity.pendingRedemption) {
    const c = identity.pendingRedemption;
    const signature = hex(
      await crypto.subtle.sign(
        "Ed25519",
        identity.privateKey,
        new TextEncoder().encode(transcript("status", c)),
      ),
    );
    try {
      const status = await ownerPost("/api/enrollment/v1/status", {
        request_id: c.request_id,
        signature,
      });
      if (status.status === "approved") return redeemIdentity(identity, c);
      console.warn(
        `[vauxr] Pending browser enrollment is no longer active (status=${String(status.status)}); re-enrolling automatically...`,
      );
      needsRecover = true;
    } catch (error) {
      // Preserve owner authority boundary: never auto-recover on 401/403/429/5xx.
      if (
        error instanceof ApiError &&
        (error.status === 404 || error.status === 409)
      ) {
        console.warn(
          `[vauxr] Pending browser enrollment status unavailable (status=${error.status}); re-enrolling automatically...`,
        );
        needsRecover = true;
      } else {
        throw error;
      }
    }
  }

  if (identity.enrolled && !needsRecover) {
    console.warn(
      "[vauxr] Browser device identity was retired; re-enrolling automatically...",
    );
    needsRecover = true;
  }

  if (needsRecover) {
    const operation = {
      operation_id: randomId(),
      role: "device",
      subject: identity.deviceId,
      action: "recover",
    };
    const rows = JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]");
    sessionStorage.setItem(
      "vauxr-operations",
      JSON.stringify([...rows, operation]),
    );
    window.dispatchEvent(new Event("lifecycle-operation"));
    try {
      await ownerPost("/api/lifecycle/v1/recover", {
        operation_id: operation.operation_id,
        role: operation.role,
        subject: operation.subject,
      });
    } catch (error) {
      // Owner authentication runs before subject lookup on the server; 404 means
      // the owner is authenticated but this device ID is unknown (e.g. wiped server data).
      // 401/403 must always bubble up untouched to preserve owner authority boundaries.
      if (
        error instanceof ApiError &&
        error.status === 404 &&
        (!error.code || error.code === "not_found")
      ) {
        console.warn(
          "[vauxr] Stored browser device identity is unknown on this server; clearing stale local identity and enrolling fresh...",
        );
        await clearIdentity();
        identity = await createFreshIdentity();
      } else {
        throw error;
      }
    }
  }
  const name = "Browser voice";
  const c = await ownerPost("/api/enrollment/v1/request", {
    kind: "browser",
    public_key: identity.publicKey,
    display_name: name,
  });
  const validId = typeof c.device_id === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(c.device_id);
  if (
    c.version !== 1 ||
    c.origin !== identity.origin ||
    c.kind !== "browser" ||
    c.public_key !== identity.publicKey ||
    (identity.enrolled ? c.device_id !== identity.deviceId : !validId) ||
    c.display_name !== name ||
    !/^[a-f0-9]{32}$/.test(c.server_id) ||
    !/^[a-f0-9]{32}$/.test(c.request_id) ||
    !/^[a-f0-9]{64}$/.test(c.nonce) ||
    !/^[a-f0-9]{32}$/.test(c.owner_generation) ||
    !Number.isInteger(c.expires_at) ||
    c.expires_at <= Date.now() / 1000 ||
    (identity.serverId && identity.serverId !== c.server_id)
  )
    throw new Error("Enrollment binding mismatch. No proof sent.");
  identity.deviceId = c.device_id;
  identity.serverId = c.server_id;
  await saveIdentity(identity);
  const sign = async (action: string) =>
    hex(
      await crypto.subtle.sign(
        "Ed25519",
        identity.privateKey,
        new TextEncoder().encode(transcript(action, c)),
      ),
    );
  const proof = await ownerPost("/api/enrollment/v1/prove", {
    request_id: c.request_id,
    signature: await sign("prove"),
  });
  await ownerPost("/api/enrollment/v1/initiate", {
    request_id: c.request_id,
    code: proof.code,
  });
  await ownerPost("/api/enrollment/v1/approve", {
    request_id: c.request_id,
    code: proof.code,
  });
  // Retain uncertainty before the one-shot redemption. Never silently create another key.
  identity.enrolled = true;
  identity.pendingRedemption = c;
  await saveIdentity(identity);
  return redeemIdentity(identity, c);
}
async function redeemIdentity(
  identity: BrowserIdentity,
  c: Record<string, unknown>,
) {
  const signature = hex(
    await crypto.subtle.sign(
      "Ed25519",
      identity.privateKey,
      new TextEncoder().encode(transcript("redeem", c)),
    ),
  );
  const result = await ownerPost("/api/enrollment/v1/redeem", {
    request_id: c.request_id,
    signature,
  });
  if (
    result.device_id !== identity.deviceId ||
    !/^vx_dev_[A-Za-z0-9_-]{43}$/.test(result.device_token)
  )
    throw new Error(
      "Invalid browser credential response. Choose Re-enroll this browser.",
    );
  identity.pendingRedemption = undefined;
  identity.token = result.device_token;
  identity.operationId = result.operation_id;
  await saveIdentity(identity);
  if (identity.operationId) await acknowledge(identity);
  return identity;
}
async function acknowledge(identity: BrowserIdentity) {
  await clientPost("ack", identity.token!, {
    operation_id: identity.operationId,
    saved: true,
  });
  identity.operationId = undefined;
  await saveIdentity(identity);
}
export async function maintainIdentity(identity: BrowserIdentity) {
  if (identity.operationId) await acknowledge(identity);
  const operation = await clientPost("poll", identity.token!);
  if (operation.state === "pending" || operation.state === "queued") {
    const result = await clientPost("deliver", identity.token!, {
      operation_id: operation.operation_id,
    });
    if (
      result.operation_id !== operation.operation_id ||
      result.role !== "device" ||
      result.subject !== identity.deviceId ||
      !/^vx_dev_[A-Za-z0-9_-]{43}$/.test(result.credential)
    )
      throw new Error(
        "Invalid credential delivery. Choose Re-enroll this browser.",
      );
    const replacement = {
      ...identity,
      token: result.credential,
      operationId: operation.operation_id,
    };
    await saveIdentity(replacement); // Atomic replacement, strict commit, readback, then ACK.
    Object.assign(identity, replacement);
    await acknowledge(identity);
  } else if (operation.state === "delivered" || operation.state === "expired") {
    throw new DeviceRecoveryRequiredError(
      "Credential delivery was not acknowledged. Choose Re-enroll this browser.",
    );
  }
}
export async function retireBrowser() {
  // The active voice tab releases this lock after all in-flight enrollment/storage work.
  const retire = async () => {
    const identity = await readIdentity();
    if (!identity?.enrolled) return;
    const key = "vauxr-browser-revoke";
    const id = sessionStorage.getItem(key) || randomId();
    sessionStorage.setItem(key, id); // Public operation metadata only, retained before POST.
    try {
      await ownerPost("/api/lifecycle/v1/revoke", {
        operation_id: id,
        role: "device",
        subject: identity.deviceId,
      });
    } catch (error) {
      if (
        error instanceof ApiError &&
        error.status === 404 &&
        (!error.code || error.code === "not_found")
      ) {
        console.warn(
          "[vauxr] Stored browser device identity was already absent on server during logout; clearing local token.",
        );
      } else {
        throw error;
      }
    }
    identity.token = undefined;
    identity.operationId = undefined;
    await saveIdentity(identity);
    sessionStorage.removeItem(key);
  };
  const channel = new BroadcastChannel("vauxr-voice");
  channel.postMessage("stop");
  channel.close();
  if (navigator.locks)
    await navigator.locks.request("vauxr-browser-voice", retire);
  else await retire();
}
