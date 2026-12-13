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
export async function ownerFetch(path: string, init: RequestInit = {}) {
  if (!path.startsWith("/api/") || path.includes("?") || path.includes("#"))
    throw new Error("Invalid API path");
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

export async function jsonResponse(response: Response) {
  if (!response.ok) {
    // Only map allowlisted fixed error codes; never reflect response bodies, identifiers, or credentials.
    let mapped: string | null = null;
    try {
      const data = await response.json();
      if (data && typeof data === "object") {
        mapped = ownerErrorMessage(
          (data as Record<string, unknown>).error,
          (data as Record<string, unknown>).reason,
        );
      }
    } catch {
      /* ignore non-JSON error responses */
    }
    if (mapped) throw new Error(mapped);
    throw new Error(
      `Request failed (${response.status}). ${response.status === 429 ? "Wait one minute before retrying." : "Refresh status before retrying a change; its outcome may be uncertain."}`,
    );
  }
  return response.json();
}
export async function ownerPost(path: string, body: object = {}) {
  return jsonResponse(
    await ownerFetch(path, { method: "POST", body: JSON.stringify(body) }),
  );
}
export async function clientPost(
  action: string,
  token: string,
  body: object = {},
) {
  return jsonResponse(
    await fetch(`/api/lifecycle/v1/${action}`, {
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
  );
}
export function randomId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}
