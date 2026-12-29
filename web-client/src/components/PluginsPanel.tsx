import { useCallback, useEffect, useState } from "react";
import { ownerFetch, jsonResponse } from "../auth/api";
import RefreshButton from "./RefreshButton";
import PluginSchemaForm, {
  type CredentialStatus,
  type PluginFieldOptions,
  type PluginSettingsPayload,
  type SettingField,
} from "./PluginSchemaForm";
import PluginPermissionsForm, {
  type CapabilityRequest,
} from "./PluginPermissionsForm";

export type PluginConflict = {
  kind: string;
  slot?: string;
  target?: string;
  device_id?: string;
  agent_id?: string;
  integration_id?: string;
};

export type PluginEntry = {
  id: string;
  name: string;
  distribution?: string;
  source?: string;
  managed?: boolean;
  version?: string;
  description?: string;
  homepage?: string;
  capabilities?: string[];
  multi_instance?: boolean;
  enabled?: boolean;
  status?: "enabled" | "disabled" | "failed";
  error_code?: string;
  error?: string;
  settings_schema?: SettingField[];
  settings?: {
    values: Record<string, string | number | boolean>;
    secrets: Record<string, boolean>;
    credential_status?: Record<string, CredentialStatus>;
  };
  requested_capabilities?: CapabilityRequest[];
  capability_grants?: Record<string, string[]>;
  options?: PluginFieldOptions;
};

const CAPABILITY_LABELS: Record<string, string> = {
  stt: "STT",
  tts: "TTS",
  realtime: "Realtime",
  agent: "Agent",
  connector: "Connector",
};

function formatConflict(conflict: PluginConflict): string {
  if (conflict.kind === "speech_default") {
    return `Global speech default: ${conflict.slot ?? "slot"}`;
  }
  if (conflict.kind === "speech_device") {
    return `Device ${conflict.device_id ?? "unknown"} (${conflict.slot ?? "speech"})`;
  }
  if (conflict.kind === "speech_agent") {
    return `Agent ${conflict.agent_id ?? "unknown"} (${conflict.slot ?? "speech"})`;
  }
  if (conflict.kind === "agent_assignment") {
    return `Device ${conflict.device_id ?? "unknown"} assigned to agent ${conflict.agent_id ?? ""}`.trim();
  }
  if (conflict.kind === "available_agent") {
    return `Device ${conflict.device_id ?? "unknown"} available agent list`;
  }
  if (conflict.kind === "active_agent") {
    return `Active default agent (${conflict.agent_id ?? ""})`;
  }
  if (conflict.kind === "registered_agent") {
    return `Registered agent (${conflict.agent_id ?? ""})`;
  }
  if (conflict.kind === "paired_connector") {
    return `Paired connector integration ${conflict.integration_id ?? ""} (${conflict.agent_id ?? ""})`.trim();
  }
  if (conflict.kind === "active_turn") {
    return `In-flight voice turn on device ${conflict.device_id ?? "unknown"}`;
  }
  return conflict.kind;
}

export default function PluginsPanel({
  onDirtyChange,
  onNavigate,
}: {
  onDirtyChange?: (dirty: boolean) => void;
  onNavigate?: (screen: string) => void;
}) {
  const [plugins, setPlugins] = useState<PluginEntry[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [dirtyIds, setDirtyIds] = useState<string[]>([]);
  const [statusById, setStatusById] = useState<Record<string, string>>({});
  const [errorById, setErrorById] = useState<Record<string, string>>({});
  const [testResultById, setTestResultById] = useState<
    Record<
      string,
      { state: "ready" | "unconfigured" | "unavailable"; detail: string }
    >
  >({});
  const [conflictsById, setConflictsById] = useState<
    Record<string, { message: string; conflicts: PluginConflict[] }>
  >({});

  const dirty = dirtyIds.length > 0;
  useEffect(() => {
    onDirtyChange?.(dirty);
    return () => onDirtyChange?.(false);
  }, [dirty, onDirtyChange]);

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const response = await ownerFetch("/api/plugins", { signal });
      const value = (await jsonResponse(response)) as PluginEntry[];
      setPlugins(value);
      setLoaded(true);
      setError("");
      setDirtyIds([]);
    } catch {
      if (!signal?.aborted) {
        setError("Plugin catalog unavailable. Refresh to retry.");
      }
    }
  }, []);

  useEffect(() => {
    const control = new AbortController();
    void load(control.signal);
    return () => control.abort();
  }, [load]);

  const managedPlugins = plugins.filter((p) => p.managed);
  const distributionPlugins = plugins.filter((p) => Boolean(p.distribution));

  async function togglePlugin(plugin: PluginEntry, nextEnabled: boolean) {
    setBusyId(plugin.id);
    setErrorById((prev) => ({ ...prev, [plugin.id]: "" }));
    setStatusById((prev) => ({ ...prev, [plugin.id]: "" }));
    setTestResultById((prev) => {
      const next = { ...prev };
      delete next[plugin.id];
      return next;
    });
    setConflictsById((prev) => {
      const next = { ...prev };
      delete next[plugin.id];
      return next;
    });

    try {
      const response = await ownerFetch(
        `/api/plugins/${encodeURIComponent(plugin.id)}`,
        {
          method: "PATCH",
          body: JSON.stringify({ enabled: nextEnabled }),
        },
      );
      if (response.status === 409) {
        const body = (await response.json()) as {
          error?: string;
          conflicts?: PluginConflict[];
        };
        setConflictsById((prev) => ({
          ...prev,
          [plugin.id]: {
            message:
              body.error ||
              "Cannot disable this plugin while it is selected in active configuration.",
            conflicts: Array.isArray(body.conflicts) ? body.conflicts : [],
          },
        }));
        return;
      }
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as {
          error?: string;
        };
        setErrorById((prev) => ({
          ...prev,
          [plugin.id]:
            body.error || "Could not update plugin state. Refresh and try again.",
        }));
        return;
      }
      const updated = (await response.json()) as PluginEntry;
      setPlugins((prev) =>
        prev.map((item) => (item.id === updated.id ? updated : item)),
      );
      setStatusById((prev) => ({
        ...prev,
        [plugin.id]: updated.enabled ? "Plugin enabled." : "Plugin disabled.",
      }));
    } catch {
      setErrorById((prev) => ({
        ...prev,
        [plugin.id]: "Could not update plugin state. Refresh and try again.",
      }));
    } finally {
      setBusyId(null);
    }
  }

  async function savePluginSettings(
    plugin: PluginEntry,
    payload: PluginSettingsPayload,
  ) {
    setBusyId(plugin.id);
    setErrorById((prev) => ({ ...prev, [plugin.id]: "" }));
    setStatusById((prev) => ({ ...prev, [plugin.id]: "" }));
    try {
      const response = await ownerFetch(
        `/api/plugins/${encodeURIComponent(plugin.id)}/settings`,
        {
          method: "PUT",
          body: JSON.stringify(payload),
        },
      );
      if (!response.ok) {
        setErrorById((prev) => ({
          ...prev,
          [plugin.id]:
            "Plugin settings could not be saved. Check required fields and refresh before retrying. Re-enter a secret only to replace it.",
        }));
        return;
      }
      const view = (await response.json()) as {
        values: Record<string, string | number | boolean>;
        secrets: Record<string, boolean>;
        credential_status?: Record<string, CredentialStatus>;
        options?: PluginFieldOptions;
      };
      setPlugins((prev) =>
        prev.map((item) =>
          item.id === plugin.id
            ? {
                ...item,
                settings: {
                  values: view.values,
                  secrets: view.secrets,
                  credential_status:
                    view.credential_status ?? item.settings?.credential_status,
                },
                options: view.options ?? item.options,
              }
            : item,
        ),
      );
      setDirtyIds((ids) => ids.filter((id) => id !== plugin.id));
      setTestResultById((prev) => {
        const next = { ...prev };
        delete next[plugin.id];
        return next;
      });
      setStatusById((prev) => ({ ...prev, [plugin.id]: "Settings saved." }));
    } catch {
      setErrorById((prev) => ({
        ...prev,
        [plugin.id]:
          "Plugin settings could not be saved. Check required fields and refresh before retrying. Re-enter a secret only to replace it.",
      }));
    } finally {
      setBusyId(null);
    }
  }

  async function testPluginConnection(plugin: PluginEntry) {
    setTestingId(plugin.id);
    setErrorById((prev) => ({ ...prev, [plugin.id]: "" }));
    try {
      const response = await ownerFetch(
        `/api/plugins/${encodeURIComponent(plugin.id)}/test`,
        { method: "POST" },
      );
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as {
          error?: string;
        };
        setTestResultById((prev) => ({
          ...prev,
          [plugin.id]: {
            state: "unavailable",
            detail: body.error || "Connection test failed.",
          },
        }));
        return;
      }
      const body = (await response.json()) as {
        state?: string;
        detail?: string;
      };
      const state =
        body.state === "ready" ||
        body.state === "unconfigured" ||
        body.state === "unavailable"
          ? body.state
          : "unavailable";
      setTestResultById((prev) => ({
        ...prev,
        [plugin.id]: { state, detail: body.detail ?? "" },
      }));
    } catch {
      setTestResultById((prev) => ({
        ...prev,
        [plugin.id]: {
          state: "unavailable",
          detail: "Connection test failed.",
        },
      }));
    } finally {
      setTestingId(null);
    }
  }

  async function savePluginCapabilities(
    plugin: PluginEntry,
    grants: Record<string, string[]>,
  ) {
    setBusyId(plugin.id);
    setErrorById((prev) => ({ ...prev, [plugin.id]: "" }));
    setStatusById((prev) => ({ ...prev, [plugin.id]: "" }));
    try {
      const response = await ownerFetch(
        `/api/plugins/${encodeURIComponent(plugin.id)}/capabilities`,
        {
          method: "PUT",
          body: JSON.stringify({ grants }),
        },
      );
      if (!response.ok) {
        setErrorById((prev) => ({
          ...prev,
          [plugin.id]: "Permissions could not be saved. Refresh and try again.",
        }));
        return;
      }
      const view = (await response.json()) as {
        capability_grants: Record<string, string[]>;
        options?: PluginFieldOptions;
      };
      setPlugins((prev) =>
        prev.map((item) =>
          item.id === plugin.id
            ? {
                ...item,
                capability_grants: view.capability_grants,
                options: view.options ?? item.options,
              }
            : item,
        ),
      );
      setDirtyIds((ids) => ids.filter((id) => id !== plugin.id));
      setStatusById((prev) => ({
        ...prev,
        [plugin.id]: "Permissions saved.",
      }));
    } catch {
      setErrorById((prev) => ({
        ...prev,
        [plugin.id]: "Permissions could not be saved. Refresh and try again.",
      }));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="settings-stack">
      <section className="settings-stack" aria-label="Installed plugins">
        <div className="settings-intro">
          <span className="eyebrow">Runtime</span>
          <h2>Installed plugins</h2>
          <p>
            Manage discovered Vauxr runtime plugins, inspect capabilities, toggle
            active state, and configure declared plugin settings.
          </p>
        </div>
        <RefreshButton
          label="Refresh plugins"
          busy={busyId !== null}
          onClick={async () => {
            if (!dirty || confirm("Discard unsaved plugin edits?")) {
              await load();
            }
          }}
        />
        {error && <p role="alert">{error}</p>}
        {!loaded && !error && <p role="status">Loading plugins…</p>}
        {loaded && managedPlugins.length === 0 && (
          <div className="settings-empty">
            <h3>No runtime plugins discovered</h3>
            <p>
              Install a Python package declaring the{" "}
              <code>vauxr.plugins</code> entry-point group and restart the
              server to manage it here.
            </p>
          </div>
        )}
        {managedPlugins.map((plugin) => {
          const isBusy = busyId === plugin.id;
          const isTesting = testingId === plugin.id;
          const conflict = conflictsById[plugin.id];
          const pluginError = errorById[plugin.id];
          const pluginStatus = statusById[plugin.id];
          const testResult = testResultById[plugin.id];
          const stateClass =
            plugin.status === "enabled"
              ? "plugin-status-enabled"
              : plugin.status === "failed"
                ? "plugin-status-failed"
                : "plugin-status-disabled";
          const stateLabel =
            plugin.status === "enabled"
              ? "Enabled"
              : plugin.status === "failed"
                ? "Failed"
                : "Disabled";
          const sourceLabel =
            plugin.source === "bundled" ? "Bundled" : "Third-party";

          return (
            <article
              key={plugin.id}
              aria-label={`${plugin.name} runtime plugin`}
              className="card settings-form plugin-card"
            >
              <div className="plugin-card-header">
                <div className="plugin-title-group">
                  <h3>{plugin.name}</h3>
                  <div className="plugin-meta-pills">
                    {plugin.version && (
                      <span className="pill">v{plugin.version}</span>
                    )}
                    <span className="pill">{sourceLabel}</span>
                    <span className={`pill ${stateClass}`}>{stateLabel}</span>
                    {plugin.multi_instance && (
                      <span className="pill">Multi-instance</span>
                    )}
                  </div>
                </div>
                <label className="check-field plugin-toggle">
                  <input
                    type="checkbox"
                    role="switch"
                    aria-label={`Enable ${plugin.name}`}
                    checked={Boolean(plugin.enabled)}
                    disabled={isBusy || plugin.status === "failed"}
                    onChange={(e) => void togglePlugin(plugin, e.target.checked)}
                  />
                  <span>{plugin.enabled ? "Enabled" : "Disabled"}</span>
                </label>
              </div>

              {plugin.description && <p>{plugin.description}</p>}

              {plugin.capabilities && plugin.capabilities.length > 0 && (
                <ul
                  className="plugin-capabilities"
                  aria-label={`${plugin.name} capabilities`}
                >
                  {plugin.capabilities.map((cap) => (
                    <li key={cap} className="pill plugin-cap-badge">
                      {CAPABILITY_LABELS[cap] ?? cap}
                    </li>
                  ))}
                </ul>
              )}

              {plugin.capabilities?.includes("connector") && onNavigate && (
                <div className="plugin-connector-callout">
                  <p>
                    Pair and manage external runtimes for this connector in{" "}
                    <strong>Apps &amp; Integrations</strong>.
                  </p>
                  <button
                    type="button"
                    className="neutral-action"
                    onClick={() => onNavigate("apps")}
                  >
                    Pair in Apps &amp; Integrations
                  </button>
                </div>
              )}

              {plugin.homepage && (
                <p>
                  <a href={plugin.homepage} target="_blank" rel="noreferrer">
                    Plugin documentation
                  </a>
                </p>
              )}

              {plugin.status === "failed" && (
                <p role="alert">
                  {plugin.error || "Plugin failed to load or start."}
                </p>
              )}

              {conflict && (
                <div role="alert" className="plugin-conflict-alert">
                  <strong>Plugin is currently in use</strong>
                  <p>{conflict.message}</p>
                  {conflict.conflicts.length > 0 && (
                    <ul>
                      {conflict.conflicts.map((item, idx) => (
                        <li key={`${item.kind}-${idx}`}>
                          {formatConflict(item)}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              {plugin.enabled &&
                plugin.status === "enabled" &&
                Boolean(plugin.settings_schema && plugin.settings_schema.length > 0) && (
                <div className="plugin-test-row">
                  <button
                    type="button"
                    className="secondary"
                    disabled={isBusy || isTesting}
                    onClick={() => void testPluginConnection(plugin)}
                  >
                    {isTesting ? "Testing…" : "Test connection"}
                  </button>
                  {testResult && (
                    <div role="status" className="plugin-test-result">
                      <span
                        className={`pill ${
                          testResult.state === "ready"
                            ? "plugin-status-enabled"
                            : testResult.state === "unconfigured"
                              ? "plugin-status-disabled"
                              : "plugin-status-failed"
                        }`}
                      >
                        {testResult.state === "ready"
                          ? "Ready"
                          : testResult.state === "unconfigured"
                            ? "Unconfigured"
                            : "Unavailable"}
                      </span>
                      {testResult.detail && <span>{testResult.detail}</span>}
                    </div>
                  )}
                </div>
              )}

              {pluginError && <p role="alert">{pluginError}</p>}
              {pluginStatus && <p role="status">{pluginStatus}</p>}

              {plugin.status !== "failed" &&
                plugin.settings_schema &&
                plugin.settings_schema.length > 0 && (
                  <PluginSchemaForm
                    pluginId={plugin.id}
                    fields={plugin.settings_schema}
                    values={plugin.settings?.values ?? {}}
                    secrets={plugin.settings?.secrets ?? {}}
                    credentialStatus={plugin.settings?.credential_status}
                    options={plugin.options}
                    busy={isBusy}
                    onDirty={() =>
                      setDirtyIds((ids) =>
                        ids.includes(plugin.id) ? ids : [...ids, plugin.id],
                      )
                    }
                    onSave={(payload) => savePluginSettings(plugin, payload)}
                  />
                )}

              {plugin.status !== "failed" &&
                plugin.requested_capabilities &&
                plugin.requested_capabilities.length > 0 && (
                  <PluginPermissionsForm
                    pluginId={plugin.id}
                    pluginName={plugin.name}
                    requests={plugin.requested_capabilities}
                    grants={plugin.capability_grants ?? {}}
                    webhooks={plugin.options?.webhooks ?? []}
                    clientActions={plugin.options?.client_actions ?? []}
                    busy={isBusy}
                    onDirty={() =>
                      setDirtyIds((ids) =>
                        ids.includes(plugin.id) ? ids : [...ids, plugin.id],
                      )
                    }
                    onSave={(grants) => savePluginCapabilities(plugin, grants)}
                  />
                )}
            </article>
          );
        })}
      </section>

      <section
        id="plugins"
        tabIndex={-1}
        aria-label="Integration plugins"
        className="card auth-panel p-5 space-y-3"
      >
        <h2>Integration plugins</h2>
        <p>
          External connector pairing and credential setup live in{" "}
          {onNavigate ? (
            <button
              type="button"
              className="inline-nav-link"
              onClick={() => onNavigate("apps")}
            >
              Apps &amp; Integrations
            </button>
          ) : (
            "Settings → Apps & Integrations"
          )}
          . Installing a package does not connect it or configure a model.
        </p>
        {error && <p role="alert">{error}</p>}
        {!loaded && !error && <p role="status">Loading plugins…</p>}
        {loaded && distributionPlugins.length === 0 && (
          <p>No integration packages available.</p>
        )}
        {distributionPlugins.map((plugin) => (
          <section
            key={plugin.id}
            aria-label={`${plugin.name} plugin`}
            className="space-y-2"
          >
            <h3>{plugin.name}</h3>
            {plugin.distribution === "builtin" ? (
              <p>
                Built in and enabled. Configure its independent runtime in
                Agents → Vauxr Support.
              </p>
            ) : (
              <p>
                Included agent implementation. Choose a registered
                implementation in Agents → + Add Agent and configure its model
                runtime.
              </p>
            )}
          </section>
        ))}
        <p>
          The Pipecat integration plugin is not available in this catalog yet.
        </p>
      </section>
    </div>
  );
}
