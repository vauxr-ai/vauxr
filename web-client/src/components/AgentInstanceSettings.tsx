import { useCallback, useEffect, useState } from "react";
import { jsonResponse, ownerFetch } from "../auth/api";
import LoadingIndicator from "./LoadingIndicator";
import PluginSchemaForm, {
  type CredentialStatus,
  type PluginFieldOptions,
  type PluginSettingsPayload,
  type SettingField,
} from "./PluginSchemaForm";

type InstanceSettingsView = {
  plugin_id: string;
  instance_id: string;
  fields: SettingField[];
  values: Record<string, string | number | boolean>;
  secrets: Record<string, boolean>;
  credential_status?: Record<string, CredentialStatus>;
  options?: PluginFieldOptions;
};

export default function AgentInstanceSettings({
  pluginId,
  agentId,
  fallbackFields,
}: {
  pluginId: string;
  agentId: string;
  fallbackFields: SettingField[];
}) {
  const endpoint = `/api/plugins/${encodeURIComponent(pluginId)}/instances/${encodeURIComponent(agentId)}/settings`;
  const [view, setView] = useState<InstanceSettingsView | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError("");
      try {
        const data = (await jsonResponse(
          await ownerFetch(endpoint, { signal }),
        )) as InstanceSettingsView;
        if (!signal?.aborted) {
          setView(data);
        }
      } catch (err) {
        if (!signal?.aborted) {
          setError(
            err instanceof Error
              ? err.message
              : "Agent settings unavailable. Refresh before retrying.",
          );
        }
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [endpoint],
  );

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  async function handleSave(payload: PluginSettingsPayload) {
    setBusy(true);
    setError("");
    setSaved("");
    try {
      const updated = (await jsonResponse(
        await ownerFetch(endpoint, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }),
      )) as InstanceSettingsView;
      setView(updated);
      setSaved("Agent settings saved.");
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Unable to save agent settings. Refresh before retrying.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Agent settings" className="agent-instance-settings">
      {loading && !view && <LoadingIndicator label="Loading agent settings" />}
      {error && <p role="alert">{error}</p>}
      {saved && <p role="status">{saved}</p>}
      {view && (
        <PluginSchemaForm
          pluginId={`${pluginId}:${agentId}`}
          excludeAgentId={agentId}
          fields={view.fields.length ? view.fields : fallbackFields}
          values={view.values}
          secrets={view.secrets}
          credentialStatus={view.credential_status}
          options={view.options}
          busy={busy}
          onDirty={() => setSaved("")}
          onSave={handleSave}
        />
      )}
    </section>
  );
}
