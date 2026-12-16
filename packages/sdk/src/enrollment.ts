/**
 * Vauxr enrollment v1 cryptographic flow, protocol helpers, and revocation handling.
 *
 * Works in both browsers and Node 20+ using standard WebCrypto (globalThis.crypto.subtle)
 * with zero browser-only globals in core crypto or protocol paths.
 */

import {
  createMemoryCredentialStore,
  type CredentialStore,
  type DeviceIdentity,
} from "./credentialStore.js";

export {
  createBrowserCredentialStore,
  createMemoryCredentialStore,
  type BrowserCredentialStoreOptions,
  type CredentialStore,
  type DeviceIdentity,
} from "./credentialStore.js";

/** Terminal WebSocket close code sent when a device credential has been revoked. */
export const DEVICE_REVOKED_CLOSE_CODE = 4003;

/** Frozen field order for the v1 canonical enrollment transcript. */
export const ENROLLMENT_TRANSCRIPT_FIELDS = [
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
] as const;

export type EnrollmentKind = "physical" | "browser";

export type EnrollmentAction = "prove" | "status" | "redeem" | "cancel";

export type EnrollmentStatus =
  | "challenge"
  | "ready"
  | "initiated"
  | "approved"
  | "consumed"
  | "denied"
  | "cancelled"
  | "failed"
  | "expired"
  | "stale";

const TERMINAL_STATUSES = new Set<string>([
  "consumed",
  "denied",
  "cancelled",
  "failed",
  "expired",
  "stale",
]);

const SAFE_ERROR_CODE = /^[a-z0-9_]{1,48}$/;
const HEX_32 = /^[a-f0-9]{32}$/;
const HEX_64 = /^[a-f0-9]{64}$/;
const DEVICE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const DEVICE_TOKEN_RE = /^vx_dev_[A-Za-z0-9_-]{43}$/;

export interface EnrollmentChallenge {
  version: 1;
  request_id: string;
  server_id: string;
  origin: string;
  kind: EnrollmentKind;
  public_key: string;
  device_id: string;
  nonce: string;
  expires_at: number;
  owner_generation: string;
  display_name: string;
  [key: string]: unknown;
}

export interface EnrollmentProofResponse {
  version?: number;
  status?: string;
  code: string;
  expires_at?: number;
  [key: string]: unknown;
}

export interface EnrollmentStatusResponse {
  request_id: string;
  device_id: string;
  kind: EnrollmentKind;
  display_name: string;
  status: EnrollmentStatus;
  expires_at: number;
  [key: string]: unknown;
}

export interface EnrollmentRedeemResponse {
  version?: number;
  status?: string;
  device_id: string;
  credential_id?: string;
  device_token: string;
  operation_id?: string;
  save_required?: boolean;
  [key: string]: unknown;
}

export type EnrollmentPostFn = (
  path: string,
  body: Record<string, unknown>,
  options?: { signal?: AbortSignal },
) => Promise<Record<string, unknown>>;

export class EnrollmentError extends Error {
  readonly code: string;
  readonly status?: number;
  readonly cause?: unknown;

  constructor(
    code: string,
    message: string,
    options?: { status?: number; cause?: unknown },
  ) {
    super(message);
    this.name = "EnrollmentError";
    this.code = code;
    this.status = options?.status;
    this.cause = options?.cause;
  }
}

function resolveSubtle(subtle?: SubtleCrypto): SubtleCrypto {
  const target = subtle ?? globalThis.crypto?.subtle;
  if (!target) {
    throw new EnrollmentError(
      "crypto_unavailable",
      "WebCrypto SubtleCrypto is unavailable in this environment.",
    );
  }
  return target;
}

/** Encode raw bytes as lowercase hexadecimal. */
export function bytesToHex(value: ArrayBuffer | Uint8Array): string {
  const bytes = value instanceof Uint8Array ? value : new Uint8Array(value);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * Build the exact v1 canonical enrollment transcript (compact ASCII JSON array).
 */
export function buildEnrollmentTranscript(
  action: string,
  challenge: Record<string, unknown>,
): string {
  return JSON.stringify([
    "vauxr-enrollment",
    action,
    ...ENROLLMENT_TRANSCRIPT_FIELDS.map((key) => challenge[key]),
  ]);
}

/** Sign a v1 enrollment transcript with an Ed25519 CryptoKey and return lowercase hex. */
export async function signEnrollmentTranscript(
  privateKey: CryptoKey,
  action: string,
  challenge: Record<string, unknown>,
  subtle?: SubtleCrypto,
): Promise<string> {
  const cryptoSubtle = resolveSubtle(subtle);
  const encoded = new TextEncoder().encode(
    buildEnrollmentTranscript(action, challenge),
  );
  const signature = await cryptoSubtle.sign("Ed25519", privateKey, encoded);
  return bytesToHex(signature);
}

export interface GeneratedDeviceKeyPair {
  privateKey: CryptoKey;
  publicKey: string;
  deviceId: string;
}

/**
 * Generate a fresh Ed25519 device key pair and derive its initial SHA-256 device ID.
 */
export async function generateDeviceKeyPair(options?: {
  extractable?: boolean;
  subtle?: SubtleCrypto;
}): Promise<GeneratedDeviceKeyPair> {
  const cryptoSubtle = resolveSubtle(options?.subtle);
  const pair = (await cryptoSubtle.generateKey(
    "Ed25519",
    options?.extractable ?? false,
    ["sign", "verify"],
  )) as CryptoKeyPair;
  const rawPublicKey = await cryptoSubtle.exportKey("raw", pair.publicKey);
  const publicKey = bytesToHex(rawPublicKey);
  const digest = await cryptoSubtle.digest("SHA-256", rawPublicKey);
  return {
    privateKey: pair.privateKey,
    publicKey,
    deviceId: `dev_${bytesToHex(digest)}`,
  };
}

export interface ChallengeValidationExpected {
  origin: string;
  kind: EnrollmentKind;
  publicKey: string;
  displayName: string;
  deviceId?: string;
  enrolled?: boolean;
  serverId?: string;
  nowMs?: number;
}

/** Validate all v1 enrollment challenge binding fields before signing any proof. */
export function validateEnrollmentChallenge(
  challenge: Record<string, unknown>,
  expected: ChallengeValidationExpected,
): EnrollmentChallenge {
  const nowSec = (expected.nowMs ?? Date.now()) / 1000;
  const deviceId = challenge.device_id;
  const validDeviceId =
    typeof deviceId === "string" && DEVICE_ID_RE.test(deviceId);
  const serverId = challenge.server_id;
  const requestId = challenge.request_id;
  const nonce = challenge.nonce;
  const ownerGen = challenge.owner_generation;
  const expiresAt = challenge.expires_at;

  if (
    challenge.version !== 1 ||
    challenge.origin !== expected.origin ||
    challenge.kind !== expected.kind ||
    challenge.public_key !== expected.publicKey ||
    (expected.enrolled ? deviceId !== expected.deviceId : !validDeviceId) ||
    challenge.display_name !== expected.displayName ||
    typeof serverId !== "string" ||
    !HEX_32.test(serverId) ||
    typeof requestId !== "string" ||
    !HEX_32.test(requestId) ||
    typeof nonce !== "string" ||
    !HEX_64.test(nonce) ||
    typeof ownerGen !== "string" ||
    !HEX_32.test(ownerGen) ||
    typeof expiresAt !== "number" ||
    !Number.isInteger(expiresAt) ||
    expiresAt <= nowSec ||
    (expected.serverId && expected.serverId !== serverId)
  ) {
    throw new EnrollmentError(
      "binding_mismatch",
      "Enrollment binding mismatch. No proof sent.",
    );
  }
  return challenge as EnrollmentChallenge;
}

/** Validate a redeem response against the enrolled device ID and token format. */
export function validateRedeemResponse(
  result: Record<string, unknown>,
  expectedDeviceId: string,
  errorMessage = "Invalid device credential response. Re-enrollment may be required.",
): EnrollmentRedeemResponse {
  if (
    result.device_id !== expectedDeviceId ||
    typeof result.device_token !== "string" ||
    !DEVICE_TOKEN_RE.test(result.device_token)
  ) {
    throw new EnrollmentError("invalid_response", errorMessage);
  }
  return result as EnrollmentRedeemResponse;
}

/**
 * Create a default JSON POST transport for unauthenticated enrollment endpoints
 * (works in Node 20+ and browsers).
 */
export function createEnrollmentPost(
  baseUrl: string,
  fetchImpl?: typeof fetch,
): EnrollmentPostFn {
  const parsed = new URL(baseUrl);
  const origin = parsed.origin;
  const fetcher = fetchImpl ?? globalThis.fetch;
  if (!fetcher) {
    throw new EnrollmentError(
      "fetch_unavailable",
      "Fetch API is unavailable in this environment.",
    );
  }
  return async (path, body, options) => {
    if (!path.startsWith("/api/") || path.includes("?") || path.includes("#")) {
      throw new EnrollmentError("invalid_path", "Invalid API path.");
    }
    const response = await fetcher(`${origin}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
      referrerPolicy: "no-referrer",
      body: JSON.stringify(body),
      signal: options?.signal,
    });
    if (!response.ok) {
      let code: string | undefined;
      try {
        const data = (await response.json()) as Record<string, unknown>;
        if (typeof data?.error === "string" && SAFE_ERROR_CODE.test(data.error)) {
          code = data.error;
        }
      } catch {
        // Ignore non-JSON error bodies.
      }
      throw new EnrollmentError(
        code ?? "http_error",
        `Enrollment request failed (${response.status}).`,
        { status: response.status },
      );
    }
    return (await response.json()) as Record<string, unknown>;
  };
}

export async function requestEnrollment(
  post: EnrollmentPostFn,
  params: {
    kind: EnrollmentKind;
    publicKey: string;
    displayName: string;
    signal?: AbortSignal;
  },
): Promise<Record<string, unknown>> {
  return post(
    "/api/enrollment/v1/request",
    {
      kind: params.kind,
      public_key: params.publicKey,
      display_name: params.displayName,
    },
    { signal: params.signal },
  );
}

export async function proveEnrollment(
  post: EnrollmentPostFn,
  params: {
    challenge: Record<string, unknown>;
    privateKey: CryptoKey;
    subtle?: SubtleCrypto;
    signal?: AbortSignal;
  },
): Promise<EnrollmentProofResponse> {
  const signature = await signEnrollmentTranscript(
    params.privateKey,
    "prove",
    params.challenge,
    params.subtle,
  );
  const result = await post(
    "/api/enrollment/v1/prove",
    {
      request_id: params.challenge.request_id,
      signature,
    },
    { signal: params.signal },
  );
  if (typeof result.code !== "string" || !result.code) {
    throw new EnrollmentError(
      "invalid_response",
      "Enrollment proof response did not include a confirmation code.",
    );
  }
  return result as EnrollmentProofResponse;
}

export async function initiateEnrollment(
  post: EnrollmentPostFn,
  params: {
    requestId: string;
    code: string;
    signal?: AbortSignal;
  },
): Promise<Record<string, unknown>> {
  return post(
    "/api/enrollment/v1/initiate",
    {
      request_id: params.requestId,
      code: params.code,
    },
    { signal: params.signal },
  );
}

export async function approveEnrollment(
  post: EnrollmentPostFn,
  params: {
    requestId: string;
    code: string;
    signal?: AbortSignal;
  },
): Promise<Record<string, unknown>> {
  return post(
    "/api/enrollment/v1/approve",
    {
      request_id: params.requestId,
      code: params.code,
    },
    { signal: params.signal },
  );
}

export async function checkEnrollmentStatus(
  post: EnrollmentPostFn,
  params: {
    challenge: Record<string, unknown>;
    privateKey: CryptoKey;
    subtle?: SubtleCrypto;
    signal?: AbortSignal;
  },
): Promise<EnrollmentStatusResponse> {
  const signature = await signEnrollmentTranscript(
    params.privateKey,
    "status",
    params.challenge,
    params.subtle,
  );
  return (await post(
    "/api/enrollment/v1/status",
    {
      request_id: params.challenge.request_id,
      signature,
    },
    { signal: params.signal },
  )) as EnrollmentStatusResponse;
}

export async function redeemEnrollment(
  post: EnrollmentPostFn,
  params: {
    challenge: Record<string, unknown>;
    privateKey: CryptoKey;
    expectedDeviceId: string;
    subtle?: SubtleCrypto;
    signal?: AbortSignal;
    invalidResponseMessage?: string;
  },
): Promise<EnrollmentRedeemResponse> {
  const signature = await signEnrollmentTranscript(
    params.privateKey,
    "redeem",
    params.challenge,
    params.subtle,
  );
  const result = await post(
    "/api/enrollment/v1/redeem",
    {
      request_id: params.challenge.request_id,
      signature,
    },
    { signal: params.signal },
  );
  return validateRedeemResponse(
    result,
    params.expectedDeviceId,
    params.invalidResponseMessage,
  );
}

export async function cancelEnrollment(
  post: EnrollmentPostFn,
  params: {
    challenge: Record<string, unknown>;
    privateKey: CryptoKey;
    subtle?: SubtleCrypto;
    signal?: AbortSignal;
  },
): Promise<Record<string, unknown>> {
  const signature = await signEnrollmentTranscript(
    params.privateKey,
    "cancel",
    params.challenge,
    params.subtle,
  );
  return post(
    "/api/enrollment/v1/cancel",
    {
      request_id: params.challenge.request_id,
      signature,
    },
    { signal: params.signal },
  );
}

export interface ApprovalPrompt {
  userCode: string;
  requestId: string;
  deviceId: string;
  verificationUrl: string;
  expiresAt: number;
  challenge: EnrollmentChallenge;
}

export interface EnrollDeviceOptions {
  /** Base URL of the Vauxr server (e.g. "https://vauxr.local"). Required unless post + origin are provided. */
  baseUrl?: string;
  /** Expected server origin. Defaults to new URL(baseUrl).origin. */
  origin?: string;
  /** Display name shown during owner approval (1-64 ASCII characters). */
  displayName: string;
  /**
   * Enrollment flow mode:
   * - "out-of-band": request -> prove -> onApprovalRequired -> poll /status -> redeem (default)
   * - "owner-session": request -> prove -> initiate -> approve -> redeem (same-origin owner UI)
   */
  mode?: "out-of-band" | "owner-session";
  /** Enrollment device kind. Defaults to "browser" in owner-session mode, "physical" otherwise. */
  kind?: EnrollmentKind;
  /** Pluggable credential store. Defaults to an in-memory store. */
  store?: CredentialStore;
  /** Optional pre-loaded identity to continue or re-enroll with. */
  identity?: DeviceIdentity;
  /** Custom JSON POST transport (e.g. same-origin owner cookie/CSRF fetch). */
  post?: EnrollmentPostFn;
  /** Custom fetch implementation for the default transport. */
  fetch?: typeof fetch;
  /** Custom SubtleCrypto implementation (defaults to globalThis.crypto.subtle). */
  subtle?: SubtleCrypto;
  /** Whether newly generated Ed25519 private keys are extractable (defaults to false). */
  extractableKey?: boolean;
  /**
   * Called in out-of-band mode once proof succeeds and owner approval is needed.
   * Surface the userCode and verificationUrl to the user.
   */
  onApprovalRequired?: (prompt: ApprovalPrompt) => void | Promise<void>;
  /** Poll interval in milliseconds for out-of-band status checks (defaults to 2000). */
  pollIntervalMs?: number;
  /**
   * In out-of-band mode, optionally call /api/enrollment/v1/initiate before polling /status
   * when using an authenticated transport.
   */
  initiate?: boolean;
  /** Optional lifecycle acknowledgement hook invoked after redeem persists operationId. */
  onAcknowledge?: (identity: DeviceIdentity) => Promise<void>;
  /** Abort signal to cancel polling or in-flight enrollment requests. */
  signal?: AbortSignal;
  /** Optional custom clock in milliseconds (primarily for deterministic testing). */
  nowMs?: () => number;
  /** Optional custom invalid-redeem-response error message. */
  invalidResponseMessage?: string;
}

function checkAborted(signal?: AbortSignal): void {
  if (signal?.aborted) {
    throw new EnrollmentError("aborted", "Enrollment aborted.", {
      cause: signal.reason,
    });
  }
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  checkAborted(signal);
  return new Promise<void>((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      reject(
        new EnrollmentError("aborted", "Enrollment aborted.", {
          cause: signal?.reason,
        }),
      );
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function getHttpStatus(error: unknown): number | undefined {
  if (
    error &&
    typeof error === "object" &&
    "status" in error &&
    typeof (error as { status: unknown }).status === "number"
  ) {
    return (error as { status: number }).status;
  }
  return undefined;
}

function terminalErrorMessage(status: string): string {
  switch (status) {
    case "denied":
      return "Device enrollment was denied by the owner.";
    case "cancelled":
      return "Device enrollment was cancelled.";
    case "expired":
      return "Device enrollment expired before approval.";
    case "failed":
      return "Device enrollment failed verification.";
    case "stale":
      return "Device enrollment is no longer valid.";
    case "consumed":
      return "Device enrollment was already redeemed.";
    default:
      return `Device enrollment ended with status ${status}.`;
  }
}

async function redeemAndPersist(
  post: EnrollmentPostFn,
  store: CredentialStore,
  identity: DeviceIdentity,
  challenge: Record<string, unknown>,
  options: {
    subtle?: SubtleCrypto;
    signal?: AbortSignal;
    onAcknowledge?: (identity: DeviceIdentity) => Promise<void>;
    invalidResponseMessage?: string;
  },
): Promise<DeviceIdentity> {
  const result = await redeemEnrollment(post, {
    challenge,
    privateKey: identity.privateKey,
    expectedDeviceId: identity.deviceId,
    subtle: options.subtle,
    signal: options.signal,
    invalidResponseMessage: options.invalidResponseMessage,
  });
  identity.pendingRedemption = undefined;
  identity.token = result.device_token;
  identity.operationId = result.operation_id;
  await store.set(identity);
  if (identity.operationId && options.onAcknowledge) {
    await options.onAcknowledge(identity);
  }
  return identity;
}

/**
 * Check a previously saved pendingRedemption and redeem it immediately if approved.
 * Returns the current status (and updated identity when redeemed).
 */
export async function recoverPendingEnrollment(
  post: EnrollmentPostFn,
  store: CredentialStore,
  identity: DeviceIdentity,
  options?: {
    subtle?: SubtleCrypto;
    signal?: AbortSignal;
    onAcknowledge?: (identity: DeviceIdentity) => Promise<void>;
    invalidResponseMessage?: string;
  },
): Promise<{
  status: EnrollmentStatus;
  identity?: DeviceIdentity;
}> {
  const pending = identity.pendingRedemption;
  if (!pending) {
    throw new EnrollmentError(
      "no_pending_enrollment",
      "No pending enrollment to recover.",
    );
  }
  const statusResponse = await checkEnrollmentStatus(post, {
    challenge: pending,
    privateKey: identity.privateKey,
    subtle: options?.subtle,
    signal: options?.signal,
  });
  if (statusResponse.status === "approved") {
    const redeemed = await redeemAndPersist(post, store, identity, pending, {
      subtle: options?.subtle,
      signal: options?.signal,
      onAcknowledge: options?.onAcknowledge,
      invalidResponseMessage: options?.invalidResponseMessage,
    });
    return { status: "approved", identity: redeemed };
  }
  return { status: statusResponse.status };
}

async function pollUntilApproved(
  post: EnrollmentPostFn,
  store: CredentialStore,
  identity: DeviceIdentity,
  challenge: Record<string, unknown>,
  options: {
    pollIntervalMs: number;
    subtle?: SubtleCrypto;
    signal?: AbortSignal;
    nowMs: () => number;
  },
): Promise<void> {
  while (true) {
    checkAborted(options.signal);
    const statusResponse = await checkEnrollmentStatus(post, {
      challenge,
      privateKey: identity.privateKey,
      subtle: options.subtle,
      signal: options.signal,
    });
    if (statusResponse.status === "approved") {
      return;
    }
    if (TERMINAL_STATUSES.has(statusResponse.status)) {
      identity.pendingRedemption = undefined;
      await store.set(identity);
      throw new EnrollmentError(
        statusResponse.status,
        terminalErrorMessage(statusResponse.status),
      );
    }
    const expiresAt =
      typeof challenge.expires_at === "number"
        ? challenge.expires_at
        : statusResponse.expires_at;
    if (typeof expiresAt === "number" && expiresAt <= options.nowMs() / 1000) {
      identity.pendingRedemption = undefined;
      await store.set(identity);
      throw new EnrollmentError("expired", terminalErrorMessage("expired"));
    }
    await sleep(options.pollIntervalMs, options.signal);
  }
}

/**
 * Enroll a device using Vauxr enrollment v1.
 *
 * Supports both:
 * - "out-of-band" (Node, Electron, external web apps): request -> prove ->
 *   onApprovalRequired -> poll /status -> redeem
 * - "owner-session" (same-origin owner browser): request -> prove -> initiate ->
 *   approve -> redeem
 *
 * Automatically recovers a previously saved pendingRedemption when possible.
 */
export async function enrollDevice(
  options: EnrollDeviceOptions,
): Promise<DeviceIdentity> {
  const mode = options.mode ?? "out-of-band";
  const kind: EnrollmentKind =
    options.kind ?? (mode === "owner-session" ? "browser" : "physical");
  const origin =
    options.origin ??
    (options.baseUrl ? new URL(options.baseUrl).origin : undefined);
  if (!origin) {
    throw new EnrollmentError(
      "missing_origin",
      "Either baseUrl or origin must be provided for enrollment.",
    );
  }
  const post =
    options.post ??
    (options.baseUrl
      ? createEnrollmentPost(options.baseUrl, options.fetch)
      : undefined);
  if (!post) {
    throw new EnrollmentError(
      "missing_transport",
      "Either baseUrl or post transport must be provided for enrollment.",
    );
  }
  const store = options.store ?? createMemoryCredentialStore();
  const nowMs = options.nowMs ?? (() => Date.now());
  const pollIntervalMs = options.pollIntervalMs ?? 2000;
  if (!Number.isFinite(pollIntervalMs) || pollIntervalMs <= 0) {
    throw new RangeError("pollIntervalMs must be a positive finite number.");
  }

  checkAborted(options.signal);

  let identity = options.identity ?? (await store.get());
  if (!identity) {
    const generated = await generateDeviceKeyPair({
      extractable: options.extractableKey,
      subtle: options.subtle,
    });
    identity = {
      privateKey: generated.privateKey,
      publicKey: generated.publicKey,
      deviceId: generated.deviceId,
      origin,
    };
    await store.set(identity);
  }
  if (identity.origin !== origin) {
    throw new EnrollmentError(
      "origin_mismatch",
      "Stored device identity belongs to another origin.",
    );
  }

  // Attempt pending-redemption recovery before starting a new request.
  if (identity.pendingRedemption) {
    const pending = identity.pendingRedemption;
    try {
      const recovered = await recoverPendingEnrollment(post, store, identity, {
        subtle: options.subtle,
        signal: options.signal,
        onAcknowledge: options.onAcknowledge,
        invalidResponseMessage: options.invalidResponseMessage,
      });
      if (recovered.identity) {
        return recovered.identity;
      }
      if (
        mode === "out-of-band" &&
        (recovered.status === "ready" || recovered.status === "initiated")
      ) {
        await pollUntilApproved(post, store, identity, pending, {
          pollIntervalMs,
          subtle: options.subtle,
          signal: options.signal,
          nowMs,
        });
        return redeemAndPersist(post, store, identity, pending, {
          subtle: options.subtle,
          signal: options.signal,
          onAcknowledge: options.onAcknowledge,
          invalidResponseMessage: options.invalidResponseMessage,
        });
      }
      // Pending enrollment is terminal or inactive; clear it before starting fresh.
      identity.pendingRedemption = undefined;
      await store.set(identity);
    } catch (error) {
      const status = getHttpStatus(error);
      if (status === 404 || status === 409) {
        identity.pendingRedemption = undefined;
        await store.set(identity);
      } else {
        throw error;
      }
    }
  }

  checkAborted(options.signal);

  const rawChallenge = await requestEnrollment(post, {
    kind,
    publicKey: identity.publicKey,
    displayName: options.displayName,
    signal: options.signal,
  });

  const challenge = validateEnrollmentChallenge(rawChallenge, {
    origin: identity.origin,
    kind,
    publicKey: identity.publicKey,
    displayName: options.displayName,
    deviceId: identity.deviceId,
    enrolled: identity.enrolled,
    serverId: identity.serverId,
    nowMs: nowMs(),
  });

  identity.deviceId = challenge.device_id;
  identity.serverId = challenge.server_id;
  await store.set(identity);

  checkAborted(options.signal);

  const proof = await proveEnrollment(post, {
    challenge,
    privateKey: identity.privateKey,
    subtle: options.subtle,
    signal: options.signal,
  });

  if (mode === "owner-session") {
    await initiateEnrollment(post, {
      requestId: challenge.request_id,
      code: proof.code,
      signal: options.signal,
    });
    await approveEnrollment(post, {
      requestId: challenge.request_id,
      code: proof.code,
      signal: options.signal,
    });
    // Retain uncertainty before the one-shot redemption. Never silently create another key.
    identity.enrolled = true;
    identity.pendingRedemption = challenge;
    await store.set(identity);
    return redeemAndPersist(post, store, identity, challenge, {
      subtle: options.subtle,
      signal: options.signal,
      onAcknowledge: options.onAcknowledge,
      invalidResponseMessage: options.invalidResponseMessage,
    });
  }

  // Out-of-band flow: optionally initiate, persist pending state, prompt user, poll /status, redeem.
  if (options.initiate) {
    await initiateEnrollment(post, {
      requestId: challenge.request_id,
      code: proof.code,
      signal: options.signal,
    });
  }
  identity.enrolled = true;
  identity.pendingRedemption = challenge;
  await store.set(identity);

  if (options.onApprovalRequired) {
    await options.onApprovalRequired({
      userCode: proof.code,
      requestId: challenge.request_id,
      deviceId: challenge.device_id,
      verificationUrl: `${origin}/`,
      expiresAt: challenge.expires_at,
      challenge,
    });
  }

  await pollUntilApproved(post, store, identity, challenge, {
    pollIntervalMs,
    subtle: options.subtle,
    signal: options.signal,
    nowMs,
  });

  return redeemAndPersist(post, store, identity, challenge, {
    subtle: options.subtle,
    signal: options.signal,
    onAcknowledge: options.onAcknowledge,
    invalidResponseMessage: options.invalidResponseMessage,
  });
}

export interface RevocationEvent {
  code?: number;
  reason?: string;
}

export interface HandleRevocationOptions {
  /** Credential store whose device credentials should be cleared on revocation. */
  store: CredentialStore;
  /**
   * When true, keep the Ed25519 key pair and deviceId in the store while clearing
   * token, operationId, and pendingRedemption. When false (default), clears the entire store entry.
   */
  preserveKeyPair?: boolean;
  /** Optional enrollment options to immediately trigger re-enrollment after clearing credentials. */
  reEnroll?: Omit<EnrollDeviceOptions, "store">;
  /** Optional callback invoked after credentials are cleared when automatic reEnroll is not configured. */
  onReenrollRequired?: (event?: RevocationEvent) => void | Promise<void>;
}

export interface RevocationResult {
  revoked: boolean;
  cleared: boolean;
  identity?: DeviceIdentity;
}

/** Return true if a WebSocket close code represents terminal device revocation (4003). */
export function isRevocationCloseCode(code: number | undefined): boolean {
  return code === DEVICE_REVOKED_CLOSE_CODE;
}

/**
 * Clear stored credentials after terminal device authorization revocation (WS 4003)
 * and optionally trigger or guide re-enrollment.
 */
export async function handleDeviceRevocation(
  options: HandleRevocationOptions,
  event?: RevocationEvent,
): Promise<RevocationResult> {
  if (options.preserveKeyPair) {
    const existing = await options.store.get();
    if (existing) {
      await options.store.set({
        ...existing,
        token: undefined,
        operationId: undefined,
        pendingRedemption: undefined,
      });
    }
  } else {
    await options.store.clear();
  }

  if (options.reEnroll) {
    const identity = await enrollDevice({
      ...options.reEnroll,
      store: options.store,
    });
    return { revoked: true, cleared: true, identity };
  }

  if (options.onReenrollRequired) {
    await options.onReenrollRequired(event);
  }
  return { revoked: true, cleared: true };
}

/**
 * Create a reusable WebSocket revocation handler suitable for VauxrClientOptions.onRevoked
 * or UseWebSocketOpts.onRevoked.
 */
export function createRevocationHandler(
  options: HandleRevocationOptions,
): (event?: RevocationEvent) => Promise<RevocationResult> {
  return async (event?: RevocationEvent) => {
    if (event?.code !== undefined && !isRevocationCloseCode(event.code)) {
      return { revoked: false, cleared: false };
    }
    return handleDeviceRevocation(options, event);
  };
}
