import {
  buildEnrollmentTranscript,
  createBrowserCredentialStore,
  enrollDevice,
  generateDeviceKeyPair,
  recoverPendingEnrollment,
  type DeviceIdentity,
} from "@vauxr/sdk";
import { ApiError, clientPost, ownerPost, randomId } from "./api";

class DeviceRecoveryRequiredError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DeviceRecoveryRequiredError";
  }
}

export type BrowserIdentity = DeviceIdentity;

const INVALID_BROWSER_CREDENTIAL_MSG =
  "Invalid browser credential response. Choose Re-enroll this browser.";

const browserStore = createBrowserCredentialStore();

export async function readIdentity(): Promise<BrowserIdentity | undefined> {
  return browserStore.get();
}

export async function saveIdentity(identity: BrowserIdentity) {
  await browserStore.set(identity);
}

export async function clearIdentity(): Promise<void> {
  await browserStore.clear();
}

export { buildEnrollmentTranscript as transcript };

async function createFreshIdentity(): Promise<BrowserIdentity> {
  const { privateKey, publicKey, deviceId } = await generateDeviceKeyPair();
  const identity: BrowserIdentity = {
    privateKey,
    publicKey,
    deviceId,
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
    try {
      const recovered = await recoverPendingEnrollment(
        (path, body) => ownerPost(path, body),
        browserStore,
        identity,
        {
          onAcknowledge: acknowledge,
          invalidResponseMessage: INVALID_BROWSER_CREDENTIAL_MSG,
        },
      );
      if (recovered.identity) return recovered.identity;
      console.warn(
        `[vauxr] Pending browser enrollment is no longer active (status=${String(recovered.status)}); re-enrolling automatically...`,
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
        try {
          const current: Array<{ operation_id?: string }> = JSON.parse(
            sessionStorage.getItem("vauxr-operations") || "[]",
          );
          sessionStorage.setItem(
            "vauxr-operations",
            JSON.stringify(
              current.filter(
                (row) => row.operation_id !== operation.operation_id,
              ),
            ),
          );
        } catch {
          // Ignore malformed sessionStorage; clearIdentity proceeds regardless.
        }
        window.dispatchEvent(new Event("lifecycle-operation"));
        await clearIdentity();
        identity = await createFreshIdentity();
      } else {
        throw error;
      }
    }
    if (identity.pendingRedemption) {
      identity.pendingRedemption = undefined;
      await saveIdentity(identity);
    }
  }

  return enrollDevice({
    serverUrl: location.origin,
    name: "Browser voice",
    store: browserStore,
    autoApprove: true,
    identity,
    post: (path, body) => ownerPost(path, body),
    onAcknowledge: acknowledge,
    invalidResponseMessage: INVALID_BROWSER_CREDENTIAL_MSG,
  });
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
