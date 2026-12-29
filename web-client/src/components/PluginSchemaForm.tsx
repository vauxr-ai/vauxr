import { useEffect, useState, type FormEvent } from "react";

export type SettingField = {
  key: string;
  label: string;
  type: "string" | "integer" | "boolean" | "secret" | "model_profile" | "agent_target";
  required: boolean;
  default?: unknown;
  choices: string[];
  min?: number | null;
  max?: number | null;
  env_var?: string | null;
  multiline?: boolean;
};

export type CredentialStatus = {
  env_var: string | null;
  env_configured: boolean;
  saved_configured: boolean;
  source: "environment" | "saved";
  effective: "environment" | "saved" | "none";
};

export type ModelProfileOption = {
  id: string;
  name: string;
  provider: string;
  model: string;
};

export type AgentTargetOption = {
  id: string;
  name: string;
  kind: "agent" | "connector";
  connector_id?: string;
};

export type PluginFieldOptions = {
  model_profiles?: ModelProfileOption[];
  model_profiles_supported?: boolean;
  agent_targets?: AgentTargetOption[];
  webhooks?: { id: string; name: string }[];
  client_actions?: { name: string; description?: string }[];
};

export type PluginSettingsPayload = {
  values: Record<string, string | number | boolean>;
  secrets: Record<string, string>;
  clear_secrets: string[];
  secret_sources?: Record<string, "environment" | "saved">;
};

type Props = {
  pluginId: string;
  excludeAgentId?: string;
  fields: SettingField[];
  values: Record<string, string | number | boolean>;
  secrets: Record<string, boolean>;
  credentialStatus?: Record<string, CredentialStatus>;
  options?: PluginFieldOptions;
  busy?: boolean;
  onDirty?: () => void;
  onSave: (payload: PluginSettingsPayload) => Promise<void>;
};

function initialSources(
  fields: SettingField[],
  secrets: Record<string, boolean>,
  credentialStatus?: Record<string, CredentialStatus>,
): Record<string, "environment" | "saved"> {
  const next: Record<string, "environment" | "saved"> = {};
  for (const f of fields) {
    if (f.type === "secret" && f.env_var) {
      const status = credentialStatus?.[f.key];
      if (status?.source === "environment" || status?.source === "saved") {
        next[f.key] = status.source;
      } else if (secrets[f.key]) {
        next[f.key] = "saved";
      } else {
        next[f.key] = "saved";
      }
    }
  }
  return next;
}

export default function PluginSchemaForm({
  pluginId,
  excludeAgentId,
  fields,
  values,
  secrets,
  credentialStatus,
  options,
  busy = false,
  onDirty,
  onSave,
}: Props) {
  const [selectedSources, setSelectedSources] = useState<
    Record<string, "environment" | "saved">
  >(() => initialSources(fields, secrets, credentialStatus));

  const statusKey = JSON.stringify(credentialStatus ?? {});
  useEffect(() => {
    setSelectedSources(initialSources(fields, secrets, credentialStatus));
  }, [pluginId, statusKey]);

  const visibleFields = fields.filter(
    (f) => !(f.type === "model_profile" && options?.model_profiles_supported === false),
  );
  if (visibleFields.length === 0) return null;

  const modelProfiles = options?.model_profiles ?? [];
  const agentTargets = (options?.agent_targets ?? []).filter(
    (t) => !excludeAgentId || t.id !== excludeAgentId,
  );

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const formData = new FormData(form);
    const nextValues: Record<string, string | number | boolean> = {};
    const nextSecrets: Record<string, string> = {};
    const clearSecrets: string[] = [];
    const nextSources: Record<string, "environment" | "saved"> = {};

    for (const f of visibleFields) {
      const raw = formData.get(f.key);
      if (f.type === "secret") {
        if (f.env_var) {
          const chosen = selectedSources[f.key] ?? credentialStatus?.[f.key]?.source ?? "saved";
          nextSources[f.key] = chosen;
        }
        if (raw) nextSecrets[f.key] = String(raw);
        if (formData.get(`clear:${f.key}`)) clearSecrets.push(f.key);
        const input = form.elements.namedItem(f.key) as HTMLInputElement | null;
        if (input) input.value = "";
      } else if (f.type === "boolean") {
        nextValues[f.key] = raw === "on";
      } else if (f.type === "integer") {
        nextValues[f.key] = Number(raw);
      } else {
        nextValues[f.key] = String(raw ?? "");
      }
    }

    const payload: PluginSettingsPayload = {
      values: nextValues,
      secrets: nextSecrets,
      clear_secrets: clearSecrets,
    };
    if (Object.keys(nextSources).length > 0) {
      payload.secret_sources = nextSources;
    }
    await onSave(payload);
  }

  return (
    <form
      key={pluginId + JSON.stringify(values) + JSON.stringify(secrets) + statusKey}
      className="plugin-schema-form"
      onChange={() => onDirty?.()}
      onSubmit={handleSubmit}
    >
      <fieldset disabled={busy} className="settings-fields">
        {visibleFields.map((f) => {
          const isMultiline =
            f.type === "string" &&
            f.choices.length === 0 &&
            (f.multiline || f.key === "system_prompt");
          const rawVal = values[f.key];
          const textareaDefault =
            isMultiline && typeof f.default === "string" && f.default && rawVal === f.default
              ? ""
              : String(rawVal ?? "");
          return (
          <div key={f.key} className={isMultiline ? "field-wide" : undefined}>
            {f.type === "boolean" ? (
              <label className="check-field">
                <input
                  type="checkbox"
                  name={f.key}
                  defaultChecked={values[f.key] === true}
                />
                {f.label}
              </label>
            ) : f.type === "model_profile" ? (
              <>
                <label>
                  {f.label}
                  <select
                    name={f.key}
                    required={f.required}
                    defaultValue={String(values[f.key] ?? "")}
                  >
                    <option value="">Select a model profile…</option>
                    {modelProfiles.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name} ({p.provider} · {p.model})
                      </option>
                    ))}
                  </select>
                </label>
                {modelProfiles.length === 0 && (
                  <small>
                    No compatible model profiles configured in Model providers.
                  </small>
                )}
              </>
            ) : f.type === "agent_target" ? (
              <>
                <label>
                  {f.label}
                  <select
                    name={f.key}
                    required={f.required}
                    defaultValue={String(values[f.key] ?? "")}
                  >
                    <option value="">Select an agent target…</option>
                    {agentTargets.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name} ({t.kind === "connector" ? "Connector" : "Agent"})
                      </option>
                    ))}
                  </select>
                </label>
                {agentTargets.length === 0 && (
                  <small>
                    No enabled agents or paired connectors available.
                  </small>
                )}
              </>
            ) : f.type === "secret" && f.env_var ? (
              (() => {
                const status = credentialStatus?.[f.key];
                const envConfigured = Boolean(status?.env_configured);
                const savedConfigured = Boolean(
                  status ? status.saved_configured : secrets[f.key],
                );
                const selectedSource =
                  selectedSources[f.key] ?? status?.source ?? "saved";
                const effective =
                  status?.effective ??
                  (selectedSource === "environment"
                    ? envConfigured
                      ? "environment"
                      : "none"
                    : savedConfigured
                      ? "saved"
                      : "none");
                const activeLabel =
                  effective === "environment"
                    ? `Active: Server env ${f.env_var}`
                    : effective === "saved"
                      ? "Active: Saved server credential"
                      : "Active: Not configured";
                const activeClass =
                  effective === "none"
                    ? "plugin-status-disabled"
                    : "plugin-status-enabled";
                return (
                  <div className="plugin-credential-group">
                    <div className="plugin-credential-status">
                      <span className={`pill ${activeClass}`}>
                        {activeLabel}
                      </span>
                    </div>
                    <label>
                      {f.label} source
                      <select
                        name={`source:${f.key}`}
                        value={selectedSource}
                        onChange={(e) => {
                          const next =
                            e.target.value === "environment"
                              ? "environment"
                              : "saved";
                          setSelectedSources((prev) => ({
                            ...prev,
                            [f.key]: next,
                          }));
                          onDirty?.();
                        }}
                      >
                        <option value="environment">
                          Server environment variable ({f.env_var}) —{" "}
                          {envConfigured ? "Configured" : "Not set"}
                        </option>
                        <option value="saved">
                          Saved server credential —{" "}
                          {savedConfigured ? "Configured" : "Not saved"}
                        </option>
                      </select>
                    </label>
                    {selectedSource === "saved" ? (
                      <>
                        <label>
                          {f.label}
                          <input
                            name={f.key}
                            type="password"
                            autoComplete="new-password"
                            maxLength={4096}
                            required={f.required && !savedConfigured}
                            defaultValue=""
                          />
                        </label>
                        <small>
                          {savedConfigured
                            ? "Saved server credential configured. Leave blank to retain."
                            : "No saved server credential stored yet."}
                        </small>
                        <label className="check-field">
                          <input type="checkbox" name={`clear:${f.key}`} />
                          Clear saved {f.label}
                        </label>
                      </>
                    ) : (
                      <>
                        <small>
                          {envConfigured
                            ? `Using ${f.env_var} from the server environment.`
                            : `${f.env_var} is not set in the server environment.`}
                        </small>
                        {savedConfigured && (
                          <label className="check-field">
                            <input type="checkbox" name={`clear:${f.key}`} />
                            Clear saved {f.label}
                          </label>
                        )}
                      </>
                    )}
                  </div>
                );
              })()
            ) : (
              <label>
                {f.label}
                {f.choices.length > 0 ? (
                  <select
                    name={f.key}
                    required={f.required}
                    defaultValue={String(values[f.key] ?? "")}
                  >
                    {f.choices.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                ) : isMultiline ? (
                  <textarea
                    name={f.key}
                    rows={6}
                    maxLength={4096}
                    required={f.required}
                    placeholder={
                      typeof f.default === "string" && f.default
                        ? f.default
                        : undefined
                    }
                    defaultValue={textareaDefault}
                  />
                ) : (
                  <input
                    name={f.key}
                    type={
                      f.type === "secret"
                        ? "password"
                        : f.type === "integer"
                          ? "number"
                          : "text"
                    }
                    step={f.type === "integer" ? 1 : undefined}
                    autoComplete={
                      f.type === "secret" ? "new-password" : undefined
                    }
                    maxLength={4096}
                    min={f.min ?? undefined}
                    max={f.max ?? undefined}
                    required={f.required && !(f.type === "secret" && secrets[f.key])}
                    defaultValue={
                      f.type === "secret" ? "" : String(values[f.key] ?? "")
                    }
                  />
                )}
              </label>
            )}
            {f.type === "secret" && !f.env_var && (
              <>
                <small>
                  {secrets[f.key]
                    ? "Credential configured. Leave blank to retain."
                    : "Credential not configured."}
                </small>
                <label className="check-field">
                  <input type="checkbox" name={`clear:${f.key}`} />
                  Clear saved {f.label}
                </label>
              </>
            )}
          </div>
          );
        })}
      </fieldset>
      <div className="plugin-form-actions">
        <button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save settings"}
        </button>
      </div>
    </form>
  );
}
