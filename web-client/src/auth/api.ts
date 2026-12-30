// Owner authority is exclusively the same-origin HttpOnly cookie. CSRF stays in memory.
let csrf = "";
let authorityRevision = 0;
export function setCsrf(value: string) {
  if (csrf !== value) authorityRevision++;
  csrf = value;
}
/** Use owner cookies only; caller Authorization is deliberately removed.
 * Ignore an old request's 401 after authority changes, so it cannot expire a
 * replacement session. Network failure does not imply a mutation rolled back.
 */
const BLOCKED_QUERY_KEYS = /^(?:token|secret|key|password|code|auth|authorization|csrf)$/i;

export async function ownerFetch(path: string, init: RequestInit = {}) {
  if (!path.startsWith("/api/") || path.includes("#"))
    throw new Error("Invalid API path");
  const queryIndex = path.indexOf("?");
  if (queryIndex !== -1) {
    const params = new URLSearchParams(path.slice(queryIndex + 1));
    for (const key of params.keys()) {
      if (BLOCKED_QUERY_KEYS.test(key)) {
        throw new Error("Invalid API path");
      }
    }
  }
  const headers = new Headers(init.headers);
  headers.delete("Authorization");
  if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (csrf) headers.set("X-CSRF-Token", csrf);
  const revision = authorityRevision;
  const response = await fetch(path, {
    ...init,
    headers,
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
  });
  if (response.status === 401 && revision === authorityRevision)
    window.dispatchEvent(new Event("owner-expired"));
  return response;
}
function ownerErrorMessage(error: unknown, reason: unknown): string | null {
  if (error === "invalid_claim") {
    return "Console claim code is invalid or no longer active. Run the command in your server console to generate a fresh code.";
  }
  if (error === "invalid_login") {
    if (reason === "unclaimed") {
      return "This server has not been claimed yet. Run vauxr owner claim in your server console first.";
    }
    if (reason === "recovery") {
      return "Owner access is awaiting recovery. Run vauxr owner recover in your server console and submit the code.";
    }
    return "Invalid operator token. Check that you pasted the full saved token, or use Lost access to recover.";
  }
  if (error === "invalid_acknowledgement") {
    return "This operator token save step is no longer active. Run the console command again to generate a fresh token.";
  }
  if (error === "rate_limited") {
    return "Too many attempts. Wait one minute before trying again.";
  }
  if (error === "owner_unavailable") {
    return "Owner storage is temporarily unavailable. Check the server logs and try again.";
  }
  return null;
}

const SAFE_ERROR_CODE = /^[a-z0-9_]{1,48}$/;

export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly path?: string;

  constructor(message: string, status: number, code?: string, path?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.path = path;
  }
}

function safeResponsePath(url: string | undefined): string | undefined {
  if (!url) return undefined;
  try {
    return new URL(url, location.origin).pathname;
  } catch {
    return undefined;
  }
}

export async function jsonResponse(response: Response, path?: string) {
  if (!response.ok) {
    // Only map allowlisted fixed error codes; never reflect response bodies, identifiers, or credentials.
    let mapped: string | null = null;
    let code: string | undefined;
    try {
      const data = await response.json();
      if (data && typeof data === "object") {
        const rawCode = (data as Record<string, unknown>).error;
        if (typeof rawCode === "string" && SAFE_ERROR_CODE.test(rawCode)) {
          code = rawCode;
        }
        mapped = ownerErrorMessage(
          rawCode,
          (data as Record<string, unknown>).reason,
        );
      }
    } catch {
      /* ignore non-JSON error responses */
    }
    const target = path ?? safeResponsePath(response.url);
    const message =
      mapped ??
      `Request failed (${response.status}). ${response.status === 429 ? "Wait one minute before retrying." : "Refresh status before retrying a change; its outcome may be uncertain."}`;
    const context = [
      `status=${response.status}`,
      code ? `code=${code}` : "",
      target ? `path=${target}` : "",
    ]
      .filter(Boolean)
      .join(" ");
    console.warn(`[vauxr] API request failed (${context}): ${message}`);
    throw new ApiError(message, response.status, code, target);
  }
  return response.json();
}
export async function ownerPost(path: string, body: object = {}) {
  return jsonResponse(
    await ownerFetch(path, { method: "POST", body: JSON.stringify(body) }),
    path,
  );
}
export async function clientPost(
  action: string,
  token: string,
  body: object = {},
) {
  const path = `/api/lifecycle/v1/${action}`;
  return jsonResponse(
    await fetch(path, {
      method: "POST",
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
      referrerPolicy: "no-referrer",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify(body),
    }),
    path,
  );
}
export function randomId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}
