import { clientPost, ownerFetch, setCsrf } from "./api";
import { transcript } from "./browser";
import fixture from "../../../tests/fixtures/enrollment-v1-vector.json";
it("matches the frozen enrollment transcript byte for byte", () => {
  expect(transcript(fixture.action, fixture.challenge)).toBe(
    fixture.message_ascii,
  );
});
it("keeps cookie and bearer authority separate, blocks redirects and cross-origin API paths", async () => {
  const fetcher = vi.fn(async () => new Response("{}"));
  vi.stubGlobal("fetch", fetcher);
  setCsrf("memory-csrf");
  await ownerFetch("/api/devices", {
    method: "PATCH",
    headers: { Authorization: "Bearer forbidden" },
  });
  const owner = fetcher.mock.calls[0] as unknown as [string, RequestInit];
  expect(owner[1].credentials).toBe("same-origin");
  expect(new Headers(owner[1].headers).has("Authorization")).toBe(false);
  expect(new Headers(owner[1].headers).get("X-CSRF-Token")).toBe("memory-csrf");
  await clientPost("ack", "scoped-device", {
    operation_id: "public-id",
    saved: true,
  });
  const client = fetcher.mock.calls[1] as unknown as [string, RequestInit];
  expect(client[1].credentials).toBe("omit");
  expect(client[1].redirect).toBe("error");
  expect(new Headers(client[1].headers).has("X-CSRF-Token")).toBe(false);
  await expect(
    ownerFetch("https://other.example/api/devices"),
  ).rejects.toThrow();
  await expect(
    ownerFetch("/api/devices?token=forbidden"),
  ).rejects.toThrow();
  await ownerFetch("/api/devices?include_offline=true");
  const withQuery = fetcher.mock.calls[2] as unknown as [string, RequestInit];
  expect(withQuery[0]).toBe("/api/devices?include_offline=true");
  expect(withQuery[1].credentials).toBe("same-origin");
});

it("ignores an old request's 401 after a newer login, but expires current authority", async () => {
  let release!: (response: Response) => void;
  vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(resolve => { release = resolve; })));
  const expired = vi.fn();
  window.addEventListener("owner-expired", expired);
  try {
    setCsrf("old-session");
    const old = ownerFetch("/api/devices");
    setCsrf("new-session");
    release(new Response("{}", { status: 401 }));
    await old;
    expect(expired).not.toHaveBeenCalled();
    const current = ownerFetch("/api/auth/session");
    release(new Response("{}", { status: 401 }));
    await current;
    expect(expired).toHaveBeenCalledTimes(1);
  } finally {
    window.removeEventListener("owner-expired", expired);
    setCsrf("");
  }
});

it("preserves raster upload media type without weakening owner authority", async () => {
  const fetcher = vi.fn(async () => new Response("{}"));
  vi.stubGlobal("fetch", fetcher); setCsrf("upload-csrf");
  await ownerFetch("/api/agents/agent/avatar", {method:"POST",headers:{"Content-Type":"image/png",Authorization:"Bearer forbidden"},body:new Blob(["png"])});
  const init = (fetcher.mock.calls[0] as unknown as [string,RequestInit])[1];
  const headers = new Headers(init.headers);
  expect(headers.get("Content-Type")).toBe("image/png");
  expect(headers.get("X-CSRF-Token")).toBe("upload-csrf");
  expect(headers.has("Authorization")).toBe(false);
  expect(init.credentials).toBe("same-origin"); expect(init.redirect).toBe("error");
});
