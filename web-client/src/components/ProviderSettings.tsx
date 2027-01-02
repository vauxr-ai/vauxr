import AnnouncementMessage from "./AnnouncementMessage";
import RefreshButton from "./RefreshButton";
import { useEffect, useId, useRef, useState } from "react";
import { jsonResponse, ownerFetch } from "../auth/api";
import LocalityPill from "./LocalityPill";
import { classifyEndpointLocality, localityLabel, resolveLocality, type EndpointLocality } from "../locality";

export type AuthMode = "none" | "environment" | "inline";
export type ModelKind = "llm" | "stt" | "tts" | "live";
export type ModelEntry = {
  id: string;
  kind: ModelKind;
  voices: string[];
};

const MODEL_KIND_LABELS: Record<ModelKind, string> = {
  llm: "LLM",
  stt: "STT",
  tts: "TTS",
  live: "Live",
};

function normalizeModels(profile: Pick<Profile, "model" | "models">): ModelEntry[] {
  if (Array.isArray(profile.models)) {
    return profile.models.map((m) => ({
      id: m.id,
      kind: m.kind,
      voices: Array.isArray(m.voices) ? m.voices : [],
    }));
  }
  if (profile.model) {
    return [{ id: profile.model, kind: "llm", voices: [] }];
  }
  return [];
}

function summarizeModels(profile: Pick<Profile, "model" | "models">): string {
  const list = normalizeModels(profile);
  if (list.length === 0) return "No models configured";
  if (list.length === 1) return list[0].id;
  const kinds = Array.from(new Set(list.map((m) => MODEL_KIND_LABELS[m.kind])));
  return `${list.length} models · ${kinds.join(", ")}`;
}

export type ProviderSpecMeta = {
  id: string;
  label: string;
  protocol: "openai" | "anthropic" | "google" | "ollama";
  default_endpoint: string;
  allowed_auth: AuthMode[];
  env_var: string | null;
  env_configured: boolean;
  require_auth_on_default_endpoint: boolean;
  restrict_env_auth_to_default_endpoint: boolean;
  speech_capable: boolean;
};

export type Profile = {
  id: string;
  name: string;
  provider: string;
  endpoint: string;
  model: string;
  models?: ModelEntry[];
  auth: AuthMode;
  credential_configured: boolean;
  locality?: EndpointLocality | null;
};
type Profiles = {
  profiles: Profile[];
  speech_auth: Record<string, string>;
  provider_specs?: ProviderSpecMeta[];
  capabilities: {
    openai_environment_configured?: boolean;
    environment_configured?: Record<string, boolean>;
  };
};
type Backend = {
  id: string;
  kind: "stt" | "tts" | "realtime";
  adapter: string;
  model: string;
  host: string;
  port: number;
  voices: string[];
};
export async function settingsRequest(
  path: string,
  body?: object,
  method = "PUT",
) {
  return jsonResponse(
    await ownerFetch(path, body ? { method, body: JSON.stringify(body) } : {}),
  );
}

function allowedAuthModes(
  spec: ProviderSpecMeta | undefined,
  endpoint: string,
): AuthMode[] {
  if (!spec) return ["environment", "inline", "none"];
  return spec.allowed_auth.filter((mode) => {
    if (
      mode === "none" &&
      spec.default_endpoint &&
      spec.require_auth_on_default_endpoint &&
      endpoint === spec.default_endpoint
    ) {
      return false;
    }
    if (
      mode === "environment" &&
      spec.default_endpoint &&
      spec.restrict_env_auth_to_default_endpoint &&
      endpoint !== spec.default_endpoint
    ) {
      return false;
    }
    return true;
  });
}

function defaultAuthForSpec(
  spec: ProviderSpecMeta | undefined,
  endpoint: string,
): AuthMode {
  const modes = allowedAuthModes(spec, endpoint);
  if (spec?.env_var && modes.includes("environment")) return "environment";
  if (spec?.protocol === "ollama" && modes.includes("none")) return "none";
  return modes[0] ?? "inline";
}

function createBlankProfile(specs: ProviderSpecMeta[]): Profile {
  const first = specs[0];
  const endpoint = first?.default_endpoint ?? "";
  return {
    id: "",
    name: "",
    provider: first?.id ?? "",
    endpoint,
    model: "",
    models: [],
    auth: defaultAuthForSpec(first, endpoint),
    credential_configured: false,
  };
}

export function ModelProviders({
  onDirtyChange,
}: {
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [data, setData] = useState<Profiles | null>(null);
  const [draft, setDraft] = useState<Profile | null>(null);
  const [isNew, setIsNew] = useState(false);
  const [original, setOriginal] = useState("");
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [secretDirty, setSecretDirty] = useState(false);
  const [newModelId, setNewModelId] = useState("");
  const [newModelKind, setNewModelKind] = useState<ModelKind>("llm");
  const [newModelVoices, setNewModelVoices] = useState("");
  const form = useRef<HTMLFormElement>(null);
  const endpointId = useId();
  const dirty = !!draft && (JSON.stringify(draft) !== original || secretDirty);
  const specs = data?.provider_specs ?? [];
  const specsById = new Map(specs.map((spec) => [spec.id, spec]));
  const selectedSpec = draft ? specsById.get(draft.provider) : undefined;
  const authOptions = draft
    ? allowedAuthModes(selectedSpec, draft.endpoint)
    : [];
  const envConfigured = draft
    ? (selectedSpec?.env_configured ??
      data?.capabilities.environment_configured?.[draft.provider] ??
      (draft.provider === "openai"
        ? Boolean(data?.capabilities.openai_environment_configured)
        : false))
    : false;
  useEffect(() => {
    onDirtyChange(dirty);
    return () => onDirtyChange(false);
  }, [dirty, onDirtyChange]);
  async function load() {
    setError("");
    try {
      setData(await settingsRequest("/api/settings/providers"));
    } catch {
      setError("Provider profiles unavailable. Refresh to retry.");
    }
  }
  useEffect(() => {
    void load();
  }, []);
  function edit(p: Profile, creating = false) {
    if (dirty && !confirm("Discard unsaved provider edits?")) return;
    const normalized: Profile = { ...p, models: normalizeModels(p) };
    setDraft(normalized);
    setIsNew(creating);
    setOriginal(JSON.stringify(normalized));
    setSecretDirty(false);
    setNewModelId("");
    setNewModelKind("llm");
    setNewModelVoices("");
    setStatus("");
    setError("");
    form.current?.reset();
  }
  return (
    <div className="settings-stack">
      <div className="settings-intro">
        <span className="eyebrow">Connections & authentication</span>
        <h2>Model providers</h2>
        <p>
          Save a model connection once and reuse it across compatible agents.
          OpenAI profiles can also supply credentials to Pipeline STT and TTS
          without sharing voice or model selections.
        </p>
      </div>
      <div className="settings-toolbar">
        <button
          disabled={busy || specs.length === 0}
          onClick={() => edit(createBlankProfile(specs), true)}
        >
          + Add provider profile
        </button>
        <RefreshButton label="Refresh profiles" busy={busy} onClick={load} />
      </div>
      {error && <p role="alert">{error}</p>}
      {status && <p role="status">{status}</p>}
      {!data && !error && <p role="status">Loading provider profiles…</p>}
      {data && data.profiles.length === 0 && (
        <div className="settings-empty">
          <h3>No saved profiles</h3>
          <p>
            Add a connection to a local or hosted model provider. Existing
            environment-backed speech providers continue to work.
          </p>
        </div>
      )}
      <div className="provider-grid">
        {data?.profiles.map((p) => (
          <button
            className="provider-tile"
            key={p.id}
            onClick={() => edit(p, false)}
            aria-pressed={draft?.id === p.id}
          >
            <span className="eyebrow">
              {specsById.get(p.provider)?.label ?? p.provider}
            </span>
            <strong>{p.name}</strong>
            <span>{summarizeModels(p)}</span>
            <span className="provider-tile-pills">
              <LocalityPill locality={resolveLocality(p.locality, p.endpoint)} />
              <span className="pill">
                {p.auth === "none"
                  ? "No credential required"
                  : p.credential_configured
                    ? "Credential configured"
                    : "Credential missing"}
              </span>
            </span>
          </button>
        ))}
      </div>
      {draft && (
        <form
          ref={form}
          className="card settings-form"
          onSubmit={async (event) => {
            event.preventDefault();
            setBusy(true);
            setError("");
            const fields = new FormData(event.currentTarget);
            const credential = String(fields.get("credential") || "");
            const clear = fields.get("clear") === "on";
            // Secret input is uncontrolled and cleared before the request. Never put it in React/browser storage.
            const input = form.current?.elements.namedItem(
              "credential",
            ) as HTMLInputElement | null;
            if (input) input.value = "";
            try {
              const { id, credential_configured: _, locality: _locality, ...profile } = draft;
              const draftModels = normalizeModels(draft);
              const firstLlm = draftModels.find((m) => m.kind === "llm")?.id ?? "";
              setData(
                await settingsRequest(
                  `/api/settings/providers/profiles/${encodeURIComponent(id)}`,
                  {
                    ...profile,
                    model: firstLlm,
                    models: draftModels,
                    ...(credential ? { credential } : {}),
                    ...(clear ? { clear_credential: true } : {}),
                  },
                ),
              );
              setDraft(null);
              setIsNew(false);
              setSecretDirty(false);
              setStatus(
                "Provider profile saved. Agent assignments are unchanged.",
              );
              window.dispatchEvent(
                new CustomEvent("speech-settings-changed", {
                  detail: { source: "settings", scope: "global" },
                }),
              );
            } catch {
              setSecretDirty(false);
              setError(
                "Profile could not be saved. Check fields and refresh saved profiles before retrying; re-enter a credential only to replace it.",
              );
            } finally {
              setBusy(false);
            }
          }}
        >
          <div className="section-heading">
            <div>
              <h3>
                {isNew ? "New provider profile" : "Edit provider profile"}
              </h3>
              <p>
                Secrets are held on the server. Leaving the credential empty
                preserves its saved value.
              </p>
            </div>
          </div>
          <fieldset disabled={busy} className="settings-fields">
            <label>
              Profile ID
              <input
                value={draft.id}
                pattern="[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}"
                maxLength={64}
                required
                disabled={!isNew}
                onChange={(e) => setDraft({ ...draft, id: e.target.value })}
              />
            </label>
            <label>
              Display name
              <input
                value={draft.name}
                maxLength={200}
                required
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              />
            </label>
            <label>
              Provider
              <select
                aria-label="Provider"
                value={draft.provider}
                disabled={!isNew}
                onChange={(e) => {
                  const nextSpec = specsById.get(e.target.value);
                  const nextEndpoint = nextSpec?.default_endpoint ?? "";
                  setDraft({
                    ...draft,
                    provider: e.target.value,
                    endpoint: nextEndpoint,
                    auth: defaultAuthForSpec(nextSpec, nextEndpoint),
                  });
                }}
              >
                {specs.map((spec) => (
                  <option key={spec.id} value={spec.id}>
                    {spec.label}
                  </option>
                ))}
                {draft.provider && !specsById.has(draft.provider) && (
                  <option value={draft.provider}>{draft.provider}</option>
                )}
              </select>
            </label>
            <div className="settings-field">
              <div className="field-label-row">
                <label htmlFor={endpointId}>Endpoint</label>
                <LocalityPill locality={classifyEndpointLocality(draft.endpoint)} />
              </div>
              <input
                id={endpointId}
                type="url"
                value={draft.endpoint}
                placeholder={
                  selectedSpec?.default_endpoint || "https://example.com/v1"
                }
                required
                maxLength={500}
                onChange={(e) => {
                  const nextEndpoint = e.target.value;
                  const nextModes = allowedAuthModes(
                    selectedSpec,
                    nextEndpoint,
                  );
                  const nextAuth = nextModes.includes(draft.auth)
                    ? draft.auth
                    : defaultAuthForSpec(selectedSpec, nextEndpoint);
                  setDraft({
                    ...draft,
                    endpoint: nextEndpoint,
                    auth: nextAuth,
                  });
                }}
              />
            </div>
            <div className="provider-models-section">
              <div className="provider-models-header">
                <div>
                  <strong>Configured models</strong>
                  <small>
                    {" "}
                    Attach one or more typed LLM, STT, TTS, or Live models to
                    this provider connection.
                  </small>
                </div>
                {data?.profiles.some((p) => p.id === draft.id) && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true);
                      setError("");
                      try {
                        const result = await settingsRequest(
                          `/api/settings/providers/profiles/${encodeURIComponent(draft.id)}/discover`,
                          {},
                          "POST",
                        );
                        const discovered: ModelEntry[] = Array.isArray(result.discovered)
                          ? result.discovered.map((entry: ModelEntry) => ({
                              id: entry.id,
                              kind: entry.kind,
                              voices: Array.isArray(entry.voices) ? entry.voices : [],
                            }))
                          : (result.models ?? []).map((id: string) => ({
                              id,
                              kind: "llm" as const,
                              voices: [],
                            }));
                        const existing = normalizeModels(draft);
                        const seen = new Set(existing.map((m) => `${m.kind}:${m.id}`));
                        const merged = [...existing];
                        let added = 0;
                        for (const entry of discovered) {
                          const key = `${entry.kind}:${entry.id}`;
                          if (!seen.has(key)) {
                            seen.add(key);
                            merged.push(entry);
                            added += 1;
                          }
                        }
                        setDraft({ ...draft, models: merged });
                        setStatus(
                          discovered.length
                            ? `${discovered.length} models discovered (${added} new). Save provider profile to persist.`
                            : "No models reported. Add models manually below.",
                        );
                      } catch {
                        setError(
                          "Discovery unavailable. Add models manually below.",
                        );
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    Refresh models
                  </button>
                )}
              </div>
              {normalizeModels(draft).length > 0 ? (
                <ul className="provider-models-list">
                  {normalizeModels(draft).map((entry) => (
                    <li
                      key={`${entry.kind}:${entry.id}`}
                      className="provider-model-row"
                    >
                      <span className="provider-model-meta">
                        <strong>{entry.id}</strong>
                        <span
                          className="pill model-kind-pill"
                          data-model-kind={entry.kind}
                        >
                          {MODEL_KIND_LABELS[entry.kind]}
                        </span>
                        {entry.voices.length > 0 && (
                          <small>Voices: {entry.voices.join(", ")}</small>
                        )}
                      </span>
                      <button
                        type="button"
                        aria-label={`Remove ${entry.id}`}
                        onClick={() =>
                          setDraft({
                            ...draft,
                            models: normalizeModels(draft).filter(
                              (m) => !(m.id === entry.id && m.kind === entry.kind),
                            ),
                          })
                        }
                      >
                        Remove
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <small>
                  No models attached yet. Use Refresh models or add a model
                  manually below.
                </small>
              )}
              <div className="provider-model-add">
                <label>
                  Add model ID
                  <input
                    value={newModelId}
                    placeholder="e.g. gpt-4o-mini or parakeet-tdt-0.6b-v3-gpu"
                    maxLength={200}
                    onChange={(e) => setNewModelId(e.target.value)}
                  />
                </label>
                <label>
                  Kind
                  <select
                    aria-label="Model kind"
                    value={newModelKind}
                    onChange={(e) => setNewModelKind(e.target.value as ModelKind)}
                  >
                    <option value="llm">LLM</option>
                    <option value="stt">STT</option>
                    <option value="tts">TTS</option>
                    <option value="live">Live</option>
                  </select>
                </label>
                {(newModelKind === "tts" || newModelKind === "live") ? (
                  <label>
                    Voices (comma-separated)
                    <input
                      value={newModelVoices}
                      placeholder="e.g. af_heart, marin"
                      maxLength={400}
                      onChange={(e) => setNewModelVoices(e.target.value)}
                    />
                  </label>
                ) : (
                  <div />
                )}
                <button
                  type="button"
                  disabled={!newModelId.trim()}
                  onClick={() => {
                    const id = newModelId.trim();
                    if (!id) return;
                    const voices =
                      newModelKind === "tts" || newModelKind === "live"
                        ? newModelVoices
                            .split(",")
                            .map((v) => v.trim())
                            .filter(Boolean)
                        : [];
                    const current = normalizeModels(draft);
                    if (current.some((m) => m.id === id && m.kind === newModelKind)) {
                      setError(`Model ${id} (${MODEL_KIND_LABELS[newModelKind]}) is already attached.`);
                      return;
                    }
                    setError("");
                    setDraft({
                      ...draft,
                      models: [...current, { id, kind: newModelKind, voices }],
                    });
                    setNewModelId("");
                    setNewModelVoices("");
                  }}
                >
                  + Add model
                </button>
              </div>
            </div>
            <label>
              Authentication
              <select
                aria-label="Authentication"
                value={draft.auth}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    auth: e.target.value as AuthMode,
                  })
                }
              >
                {authOptions.map((mode) => (
                  <option key={mode} value={mode}>
                    {mode === "environment"
                      ? `Server ${selectedSpec?.env_var || "environment"}`
                      : mode === "inline"
                        ? "Saved server credential"
                        : "No credential"}
                  </option>
                ))}
              </select>
            </label>
            <p>
              {draft.auth === "environment"
                ? envConfigured
                  ? "Environment credential configured."
                  : "Environment credential not configured."
                : draft.auth === "none"
                  ? "No credential required."
                  : draft.credential_configured
                    ? "Saved credential configured."
                    : "Saved credential not configured."}
            </p>
            {draft.auth === "inline" && (
              <label>
                Replace credential
                <input
                  type="password"
                  name="credential"
                  autoComplete="new-password"
                  maxLength={8192}
                  onChange={() => setSecretDirty(true)}
                />
              </label>
            )}
            {(selectedSpec?.allowed_auth.includes("inline") ?? true) && (
              <label className="check-field">
                <input
                  type="checkbox"
                  name="clear"
                  onChange={() => setSecretDirty(true)}
                />{" "}
                Clear saved credential (environment remains unchanged)
              </label>
            )}
          </fieldset>
          {dirty && <p role="status">Unsaved provider edits</p>}
          <div className="settings-toolbar">
            <button disabled={busy || !dirty}>
              {busy ? "Saving…" : "Save provider profile"}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                if (!dirty || confirm("Discard unsaved provider edits?")) {
                  setDraft(null);
                  setSecretDirty(false);
                }
              }}
            >
              Cancel
            </button>

          </div>
        </form>
      )}
    </div>
  );
}

export function VoiceProviders({
  kind,
  onDirtyChange,
}: {
  kind: Backend["kind"];
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [backends, setBackends] = useState<Backend[] | null>(null);
  const [adapters, setAdapters] = useState<Record<Backend["kind"], string[]> | null>(null);
  const [profiles, setProfiles] = useState<Profiles | null>(null);
  const [draft, setDraft] = useState<Backend | null>(null);
  const [original, setOriginal] = useState("");
  const [auth, setAuth] = useState("");
  const [originalAuth, setOriginalAuth] = useState("");
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [discovery, setDiscovery] = useState<{
    models: string[];
    voices: string[];
    message?: string;
  } | null>(null);
  const [defaults, setDefaults] = useState<Record<string, unknown>>({});
  const [messageDirty, setMessageDirty] = useState(false);
  const defaultDeploymentId = useId();
  const hostId = useId();
  const dirty =
    !!draft && (JSON.stringify(draft) !== original || auth !== originalAuth);
  useEffect(() => {
    onDirtyChange(dirty || messageDirty);
    return () => onDirtyChange(false);
  }, [dirty, messageDirty, onDirtyChange]);
  async function load() {
    setError("");
    try {
      const [registry, p, speech] = await Promise.all([
        settingsRequest("/api/settings/speech"),
        settingsRequest("/api/settings/providers"),
        settingsRequest("/api/speech"),
      ]);
      setBackends(registry.providers);
      setAdapters(registry.adapters ?? null);
      setProfiles(p);
      setDefaults(speech.defaults);
    } catch {
      setError("Voice configuration unavailable. Refresh to retry.");
    }
  }
  useEffect(() => {
    setDraft(null);
    setStatus("");
    void load();
  }, [kind]);
  const title =
    kind === "stt"
      ? "Speech to text"
      : kind === "tts"
        ? "Text to speech"
        : "Realtime voice";
  const key = kind === "realtime" ? "realtime_backend" : `${kind}_backend`;
  return (
    <div className="settings-stack">
      <div className="settings-intro">
        <span className="eyebrow">Voice / {kind.toUpperCase()}</span>
        <h2>{title}</h2>
        <p>
          {kind === "stt"
            ? "Turn speech into text with your configured Wyoming or OpenAI service."
            : kind === "tts"
              ? "Choose how an agent’s text becomes speech. Voices stay specific to each deployment."
              : "Configure the live audio model and voices. Realtime also requires server enablement, WebRTC and an eligible agent."}
        </p>
      </div>
      <div className="settings-toolbar">
        <button
          className="neutral-action"
          disabled={busy}
          onClick={() => {
            if (dirty && !confirm("Discard unsaved voice provider edits?"))
              return;
            setDraft({
              id: "",
              kind,
              adapter:
                adapters?.[kind]?.[0] ??
                (kind === "stt"
                  ? "wyoming"
                  : kind === "tts"
                    ? "wyoming"
                    : "openai"),
              model: "",
              host: kind === "realtime" ? "api.openai.com" : "localhost",
              port: kind === "stt" ? 10300 : kind === "tts" ? 10200 : 443,
              voices:
                kind === "stt" ? [] : kind === "realtime" ? ["marin"] : [""],
            });
            setOriginal("");
            setAuth("");
            setOriginalAuth("");
            setDiscovery(null);
          }}
        >
          + Add voice provider
        </button>
        <RefreshButton label="Refresh voice providers" busy={busy} onClick={load} />
        <span className="pill">
          {backends?.filter((b) => b.kind === kind).length ?? "…"} deployments
        </span>
      </div>
      {error && <p role="alert">{error}</p>}
      {status && <p role="status">{status}</p>}
      {!backends && !error && <p role="status">Loading voice providers…</p>}
      {backends && (
        <section className="card settings-form">
          <h3>Global {kind.toUpperCase()} default</h3>
          <p>
            Applies to new turns that inherit this default. Agent and device
            overrides are retained.
          </p>
          <div className="settings-field">
            <div className="field-label-row">
              <label htmlFor={defaultDeploymentId}>Default deployment</label>
              <LocalityPill locality={classifyEndpointLocality(backends.find((b) => b.id === defaults[key])?.host)} />
            </div>
            <select
              id={defaultDeploymentId}
              aria-label="Default deployment"
              disabled={busy}
              value={String(defaults[key] || "")}
              onChange={async (e) => {
                const id = e.target.value;
                setBusy(true);
                setError("");
                try {
                  const b = backends.find((b) => b.id === id)!;
                  const patch = {
                    [key]: id,
                    ...(kind === "realtime"
                      ? { realtime_voice: b.voices[0] }
                      : {}),
                  };
                  const next = await settingsRequest(
                    "/api/speech",
                    patch,
                    "PATCH",
                  );
                  setDefaults(next.defaults);
                  setStatus("Global voice default saved.");
                  window.dispatchEvent(new Event("speech-settings-changed"));
                } catch {
                  setError(
                    "Default could not be saved. Stop active voice and refresh before retrying.",
                  );
                } finally {
                  setBusy(false);
                }
              }}
            >
              {backends
                .filter((b) => b.kind === kind)
                .map((b) => {
                  const loc = localityLabel(classifyEndpointLocality(b.host));
                  return (
                    <option key={b.id} value={b.id}>
                      {b.id} · {b.model}{loc ? ` · ${loc}` : ""}
                    </option>
                  );
                })}
            </select>
          </div>
          {kind !== "stt" && backends.find((b) => b.id === defaults[key]) && (
            <label>
              Default voice
              <select
                aria-label="Default voice"
                disabled={busy}
                value={
                  kind === "realtime"
                    ? String(defaults.realtime_voice || "")
                    : String(
                        ((defaults.voices as Record<string, string>) || {})[
                          String(defaults[key])
                        ] ||
                          backends.find((b) => b.id === defaults[key])
                            ?.voices[0] ||
                          "",
                      )
                }
                onChange={async (e) => {
                  const voice = e.target.value;
                  setBusy(true);
                  setError("");
                  try {
                    const next = await settingsRequest(
                      "/api/speech",
                      kind === "realtime"
                        ? { realtime_voice: voice }
                        : { voices: { [String(defaults[key])]: voice } },
                      "PATCH",
                    );
                    setDefaults(next.defaults);
                    setStatus("Global voice default saved.");
                    window.dispatchEvent(new Event("speech-settings-changed"));
                  } catch {
                    setError(
                      "Voice default could not be saved. Refresh before retrying.",
                    );
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                {backends
                  .find((b) => b.id === defaults[key])
                  ?.voices.map((v) => (
                    <option key={v}>{v}</option>
                  ))}
              </select>
            </label>
          )}
        </section>
      )}
      {kind === "tts" && (
        <section className="card settings-form">
          <AnnouncementMessage onDirtyChange={setMessageDirty} />
        </section>
      )}
      <div className="provider-grid">
        {backends
          ?.filter((b) => b.kind === kind)
          .map((b) => (
            <button
              key={b.id}
              className="provider-tile"
              aria-pressed={draft?.id === b.id}
              onClick={() => {
                if (dirty && !confirm("Discard unsaved voice provider edits?"))
                  return;
                setDraft({ ...b });
                setOriginal(JSON.stringify(b));
                setAuth(profiles?.speech_auth[b.id] || "");
                setOriginalAuth(profiles?.speech_auth[b.id] || "");
                setDiscovery(null);
                setStatus("");
              }}
            >
              <span className="eyebrow">{b.adapter}</span>
              <strong>{b.id}</strong>
              <span>{b.model}</span>
              <small>
                {b.host}:{b.port}
              </small>
              <LocalityPill locality={classifyEndpointLocality(b.host)} />
            </button>
          ))}
      </div>
      {draft && (
        <form
          className="card settings-form"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setError("");
            try {
              if (JSON.stringify(draft) !== original)
                await settingsRequest(
                  `/api/settings/speech/${encodeURIComponent(draft.id)}`,
                  draft,
                );
              if (auth !== originalAuth)
                await settingsRequest("/api/settings/providers/speech-auth", {
                  backend_id: draft.id,
                  profile_id: auth || null,
                });
              setOriginal(JSON.stringify(draft));
              setOriginalAuth(auth);
              setStatus(
                "Voice provider saved. Applies to new turns; reconnect active WebRTC sessions.",
              );
              await load();
              window.dispatchEvent(
                new CustomEvent("speech-settings-changed", {
                  detail: { source: "settings", scope: "global" },
                }),
              );
            } catch {
              setError(
                "Provider change could not be completed. Stop active voice and refresh stored settings before retrying; some changes may have saved.",
              );
            } finally {
              setBusy(false);
            }
          }}
        >
          <h3>{draft.id || "New voice provider"}</h3>
          <p>
            Deployment ID and adapter remain stable for existing agent and
            device references.
          </p>
          <fieldset disabled={busy} className="settings-fields">
            {original === "" && (
              <>
                <label>
                  Deployment ID
                  <input
                    value={draft.id}
                    required
                    maxLength={64}
                    pattern="[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}"
                    onChange={(e) => setDraft({ ...draft, id: e.target.value })}
                  />
                </label>
                <label>
                  Adapter
                  <select
                    value={draft.adapter}
                    onChange={(e) =>
                      setDraft({
                        ...draft,
                        adapter: e.target.value,
                        ...(e.target.value.startsWith("openai")
                          ? { host: "api.openai.com", port: 443 }
                          : {}),
                      })
                    }
                  >
                    {(adapters?.[kind] ?? (kind === "stt"
                      ? ["wyoming", "openai"]
                      : kind === "tts"
                        ? ["wyoming", "openai"]
                        : ["openai"]
                    )).map((a) => (
                      <option key={a}>{a}</option>
                    ))}
                  </select>
                </label>
              </>
            )}
            <label>
              Model
              <input
                value={draft.model}
                required
                maxLength={200}
                list="speech-models"
                onChange={(e) => setDraft({ ...draft, model: e.target.value })}
              />
            </label>
            <datalist id="speech-models">
              {discovery?.models.map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
            <div className="settings-field">
              <div className="field-label-row">
                <label htmlFor={hostId}>Host</label>
                <LocalityPill locality={classifyEndpointLocality(draft.host)} />
              </div>
              <input
                id={hostId}
                value={draft.host}
                required
                maxLength={253}
                onChange={(e) => setDraft({ ...draft, host: e.target.value })}
              />
            </div>
            <label>
              Port
              <input
                type="number"
                min={1}
                max={65535}
                required
                value={draft.port}
                onChange={(e) =>
                  setDraft({ ...draft, port: Number(e.target.value) })
                }
              />
            </label>
            {kind !== "stt" && (
              <label className="field-wide">
                Configured voice IDs (one per line)
                <textarea
                  rows={4}
                  value={draft.voices.join("\n")}
                  onChange={(e) =>
                    setDraft({ ...draft, voices: e.target.value.split("\n") })
                  }
                />
                <small>
                  Referenced voices must remain available. Discovery suggestions
                  never overwrite your configuration.
                </small>
              </label>
            )}
            {draft.adapter === "openai" && (
              <label>
                Credential profile
                <select
                  aria-label="Credential profile"
                  value={auth}
                  onChange={(e) => setAuth(e.target.value)}
                >
                  <option value="">Server environment key</option>
                  {profiles?.profiles
                    .filter((p) => {
                      const speechSpecs = profiles.provider_specs?.filter(
                        (s) => s.speech_capable,
                      );
                      if (speechSpecs && speechSpecs.length > 0) {
                        return speechSpecs.some((s) => s.id === p.provider);
                      }
                      return p.provider === "openai";
                    })
                    .map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name} ·{" "}
                        {p.auth === "none"
                          ? "no credential"
                          : p.credential_configured
                            ? "configured"
                            : "credential missing"}
                      </option>
                    ))}
                </select>
                <small>
                  Create or update shared credentials in Model providers.
                </small>
              </label>
            )}
          </fieldset>
          {kind === "realtime" && (
            <p>
              {auth
                ? "Authentication: using selected shared credential profile."
                : `Authentication: server OPENAI_API_KEY · ${
                    profiles?.capabilities.openai_environment_configured
                      ? "configured"
                      : "not configured"
                  } (api.openai.com only; custom hosts require a credential profile).`}
            </p>
          )}
          {dirty && <p role="status">Unsaved voice provider edits</p>}
          <div className="settings-toolbar">
            <button disabled={busy || !dirty}>
              {busy ? "Saving…" : "Save voice provider"}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                if (!dirty || confirm("Discard unsaved voice provider edits?"))
                  setDraft(null);
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={busy || dirty || !draft.id || !original}
              onClick={async () => {
                setBusy(true);
                setError("");
                try {
                  const result = await settingsRequest(
                    `/api/settings/speech/${encodeURIComponent(draft.id)}/discover`,
                    {},
                    "POST",
                  );
                  setDiscovery(result);
                  setStatus(
                    result.message ||
                      "Discovery complete. Review suggestions before editing; nothing has been saved.",
                  );
                } catch {
                  setError(
                    "Discovery unavailable. Enter model and voice IDs manually.",
                  );
                } finally {
                  setBusy(false);
                }
              }}
            >
              Discover models & voices
            </button>
          </div>
          {discovery && (
            <div className="discovery-results">
              <h4>Discovery results</h4>
              <p>
                Models: {discovery.models.join(", ") || "No model IDs reported"}
              </p>
              {kind !== "stt" && (
                <p>
                  Voices: {discovery.voices.join(", ") || "No voices reported"}
                </p>
              )}
            </div>
          )}
        </form>
      )}
      <p className="settings-footnote">
        Discovery only reads service metadata. Models are installed and services
        enabled outside Vauxr; no inference or audio is started here.
      </p>
    </div>
  );
}
