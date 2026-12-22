import type { FormEvent } from "react";

export type SettingField = {
  key: string;
  label: string;
  type: "string" | "integer" | "boolean" | "secret" | "model_profile" | "agent_target";
  required: boolean;
  default?: unknown;
  choices: string[];
  min?: number | null;
  max?: number | null;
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
};

type Props = {
  pluginId: string;
  fields: SettingField[];
  values: Record<string, string | number | boolean>;
  secrets: Record<string, boolean>;
  options?: PluginFieldOptions;
  busy?: boolean;
  onDirty?: () => void;
  onSave: (payload: PluginSettingsPayload) => Promise<void>;
};

export default function PluginSchemaForm({
  pluginId,
  fields,
  values,
  secrets,
  options,
  busy = false,
  onDirty,
  onSave,
}: Props) {
  const visibleFields = fields.filter(
    (f) => !(f.type === "model_profile" && options?.model_profiles_supported === false),
  );
  if (visibleFields.length === 0) return null;

  const modelProfiles = options?.model_profiles ?? [];
  const agentTargets = options?.agent_targets ?? [];

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const formData = new FormData(form);
    const nextValues: Record<string, string | number | boolean> = {};
    const nextSecrets: Record<string, string> = {};
    const clearSecrets: string[] = [];

    for (const f of visibleFields) {
      const raw = formData.get(f.key);
      if (f.type === "secret") {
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

    await onSave({
      values: nextValues,
      secrets: nextSecrets,
      clear_secrets: clearSecrets,
    });
  }

  return (
    <form
      key={pluginId + JSON.stringify(values) + JSON.stringify(secrets)}
      className="plugin-schema-form"
      onChange={() => onDirty?.()}
      onSubmit={handleSubmit}
    >
      <fieldset disabled={busy} className="settings-fields">
        {visibleFields.map((f) => (
          <div key={f.key}>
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
            {f.type === "secret" && (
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
        ))}
      </fieldset>
      <div className="plugin-form-actions">
        <button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save settings"}
        </button>
      </div>
    </form>
  );
}
