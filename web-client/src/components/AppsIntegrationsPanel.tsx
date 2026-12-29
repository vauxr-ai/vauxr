import { useCallback, useEffect, useRef, useState } from "react";
import { jsonResponse, ownerFetch, ownerPost, randomId } from "../auth/api";
import IntegrationEnrollment from "./IntegrationEnrollment";
import RefreshButton from "./RefreshButton";
import type { PluginEntry } from "./PluginsPanel";

interface ConnectedAgent {
  id: string;
  name: string;
  type?: string;
  type_label?: string;
  active?: boolean;
  createdAt?: string;
  integration_metadata?: {
    framework?: string;
    framework_label?: string;
    configuration?: string;
  };
}

interface Operation {
  operation_id: string;
  role: string;
  subject: string;
  action: string;
  state?: string;
  expires_at?: number;
  overlap_until?: number;
}

const INSTALL_COMMAND = "openclaw plugins install clawhub:@vauxr/openclaw";

const LIFECYCLE_STATE_HELP: Record<string, string> = {
  queued: "Queued; client may be offline. No replacement saved yet.",
  pending: "Client observed the request; durable save not confirmed.",
  delivered: "Delivery attempted; durable save has NOT been acknowledged.",
  acknowledged: "Client acknowledged durable save; previous credential retired.",
  completed: "Completed after durable-save acknowledgement.",
  expired: "Expired before completion. Re-pair if access was retired.",
  revoked: "Access revoked. Re-pair required; agent configuration retained.",
};

function readOperations(): Operation[] {
  try {
    const parsed = JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function writeOperations(rows: Operation[]) {
  try {
    sessionStorage.setItem("vauxr-operations", JSON.stringify(rows));
    window.dispatchEvent(new Event("lifecycle-operation"));
  } catch {
    /* ignore storage unavailability */
  }
}

export default function AppsIntegrationsPanel({
  onNavigate,
}: {
  onNavigate?: (screen: string) => void;
}) {
  const [connectors, setConnectors] = useState<PluginEntry[]>([]);
  const [agents, setAgents] = useState<ConnectedAgent[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [busyPluginId, setBusyPluginId] = useState<string | null>(null);
  const [pluginError, setPluginError] = useState("");
  const [pluginStatus, setPluginStatus] = useState("");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [copyError, setCopyError] = useState("");
  const [lifecycleBusyId, setLifecycleBusyId] = useState<string | null>(null);
  const [lifecycleError, setLifecycleError] = useState("");
  const [offlineSubject, setOfflineSubject] = useState("");
  const [operations, setOperations] = useState<Operation[]>(readOperations);
  const copyTimer = useRef<number | null>(null);

  const serverOrigin =
    typeof window !== "undefined" && window.location?.origin
      ? window.location.origin
      : "";

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoadError("");
    const [pluginsResult, agentsResult] = await Promise.allSettled([
      ownerFetch("/api/plugins", { signal }).then((res) => jsonResponse(res)),
      ownerFetch("/api/agents", { signal }).then((res) => jsonResponse(res)),
    ]);
    if (signal?.aborted) return;

    let failed = false;
    if (pluginsResult.status === "fulfilled" && Array.isArray(pluginsResult.value)) {
      const list = (pluginsResult.value as PluginEntry[]).filter(
        (plugin) => plugin.managed && plugin.capabilities?.includes("connector"),
      );
      setConnectors(list);
    } else if (pluginsResult.status === "rejected") {
      failed = true;
    }

    if (agentsResult.status === "fulfilled" && Array.isArray(agentsResult.value)) {
      setAgents(agentsResult.value as ConnectedAgent[]);
    } else if (agentsResult.status === "rejected") {
      failed = true;
    }

    if (failed) {
      setLoadError("Could not refresh all integration details. Refresh to retry.");
    }
    setLoaded(true);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    const syncOps = () => setOperations(readOperations());
    window.addEventListener("lifecycle-operation", syncOps);
    return () => {
      controller.abort();
      window.removeEventListener("lifecycle-operation", syncOps);
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    };
  }, [load]);

  const pairedAgents = agents.filter(
    (agent) =>
      agent.id !== "openclaw-direct" &&
      (agent.type === "openclaw" ||
        agent.integration_metadata?.configuration === "enrolled"),
  );

  const enabledConnectors = connectors.filter((c) => c.enabled && c.status === "enabled");
  const hasConnectorInfo = connectors.length > 0;
  const connectorReady = !hasConnectorInfo || enabledConnectors.length > 0;

  async function enableConnector(plugin: PluginEntry) {
    setBusyPluginId(plugin.id);
    setPluginError("");
    setPluginStatus("");
    try {
      const response = await ownerFetch(
        `/api/plugins/${encodeURIComponent(plugin.id)}`,
        {
          method: "PATCH",
          body: JSON.stringify({ enabled: true }),
        },
      );
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as {
          error?: string;
        };
        setPluginError(
          body.error || `Could not enable ${plugin.name}. Refresh and try again.`,
        );
        return;
      }
      const updated = (await response.json()) as PluginEntry;
      setConnectors((prev) =>
        prev.map((item) => (item.id === updated.id ? updated : item)),
      );
      setPluginStatus(`${updated.name} connector enabled and ready for pairing.`);
    } catch {
      setPluginError(`Could not enable ${plugin.name}. Refresh and try again.`);
    } finally {
      setBusyPluginId(null);
    }
  }

  async function copyText(key: string, value: string) {
    setCopyError("");
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("Clipboard unavailable");
      }
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopiedKey(null), 2000);
    } catch {
      setCopyError("Could not copy to clipboard. Copy the value manually.");
    }
  }

  async function operateIntegrationById(
    action: "rotate" | "revoke",
    subjectId: string,
    label?: string,
  ) {
    const trimmed = subjectId.trim();
    if (!trimmed) return;
    const target = label ? `${label} (${trimmed})` : trimmed;
    const promptText =
      action === "rotate"
        ? `Rotate integration credential for ${target}? Offline rotation remains queued until the client saves and acknowledges.`
        : `Revoke integration access for ${target}? This immediately retires access; agent settings are preserved.`;
    if (!confirm(promptText)) return;

    setLifecycleBusyId(trimmed);
    setLifecycleError("");
    const op: Operation = {
      operation_id: randomId(),
      role: "integration",
      subject: trimmed,
      action,
    };
    const nextRows = [...readOperations(), op];
    writeOperations(nextRows);
    setOperations(nextRows);
    try {
      const result = await ownerPost(`/api/lifecycle/v1/${action}`, {
        operation_id: op.operation_id,
        role: op.role,
        subject: op.subject,
      });
      const updatedRows = nextRows.map((row) =>
        row.operation_id === op.operation_id ? { ...row, ...result } : row,
      );
      writeOperations(updatedRows);
      setOperations(updatedRows);
      await load();
    } catch (err) {
      setLifecycleError(
        err instanceof Error
          ? err.message
          : "Integration lifecycle request failed. Refresh status before retrying.",
      );
    } finally {
      setLifecycleBusyId(null);
    }
  }

  const latestOpBySubject = new Map<string, Operation>();
  for (const op of operations) {
    if (op.role === "integration") {
      latestOpBySubject.set(op.subject, op);
    }
  }

  return (
    <div className="settings-stack integration-flow">
      <section className="card settings-form">
        <div className="integration-flow-header">
          <div>
            <span className="eyebrow">Apps & Integrations</span>
            <h2>Connect an agent</h2>
          </div>
          <RefreshButton
            label="Refresh integrations"
            busy={busyPluginId !== null || lifecycleBusyId !== null}
            onClick={() => load()}
          />
        </div>
        <p>
          Pair an external runtime such as OpenClaw in one guided flow: verify
          connector readiness, install the client plugin, approve its enrollment
          code, and manage paired access below.
        </p>
        {loadError && <p role="alert">{loadError}</p>}

        {/* Step 1: Connector readiness */}
        <section
          aria-label="Step 1: Connector readiness"
          className="integration-step"
        >
          <div className="integration-step-heading">
            <span className="pill integration-step-badge">Step 1</span>
            <h3>Connector readiness</h3>
            {loaded && hasConnectorInfo && (
              <span
                className={`pill ${
                  connectorReady
                    ? "plugin-status-enabled"
                    : "plugin-status-disabled"
                }`}
              >
                {connectorReady ? "Ready" : "Action needed"}
              </span>
            )}
          </div>

          {!loaded && !loadError && (
            <p role="status">Checking connector plugins…</p>
          )}
          {loaded && !hasConnectorInfo && (
            <p>
              No managed connector plugins were reported. Check{" "}
              {onNavigate ? (
                <button
                  type="button"
                  className="inline-nav-link"
                  onClick={() => onNavigate("plugins")}
                >
                  Plugins
                </button>
              ) : (
                "Settings → Plugins"
              )}{" "}
              if your connector runtime is disabled.
            </p>
          )}
          {connectors.map((plugin) => {
            const isReady = Boolean(plugin.enabled && plugin.status === "enabled");
            const isFailed = plugin.status === "failed";
            const isBusy = busyPluginId === plugin.id;
            return (
              <div key={plugin.id} className="integration-connector-row">
                <div className="integration-connector-meta">
                  <strong>{plugin.name}</strong>
                  <span
                    className={`pill ${
                      isReady
                        ? "plugin-status-enabled"
                        : isFailed
                          ? "plugin-status-failed"
                          : "plugin-status-disabled"
                    }`}
                  >
                    {isReady ? "Enabled" : isFailed ? "Failed" : "Disabled"}
                  </span>
                  {plugin.description && <small>{plugin.description}</small>}
                  {isFailed && (
                    <p role="alert">
                      {plugin.error || "Connector plugin failed to load."}
                    </p>
                  )}
                </div>
                {!isReady && !isFailed && (
                  <button
                    type="button"
                    className="button-primary"
                    disabled={isBusy}
                    onClick={() => void enableConnector(plugin)}
                  >
                    {isBusy ? `Enabling ${plugin.name}…` : `Enable ${plugin.name}`}
                  </button>
                )}
              </div>
            );
          })}
          {pluginError && <p role="alert">{pluginError}</p>}
          {pluginStatus && <p role="status">{pluginStatus}</p>}
        </section>

        {/* Step 2: Install & start pairing */}
        <section
          aria-label="Step 2: Pair external runtime"
          className="integration-step"
        >
          <div className="integration-step-heading">
            <span className="pill integration-step-badge">Step 2</span>
            <h3>Install &amp; approve pairing</h3>
          </div>
          <p>
            Install the Vauxr plugin in your OpenClaw gateway, point it at this
            server address, and start enrollment. Then refresh and approve the
            matching eight-character code below.
          </p>
          <div className="integration-command-grid">
            <div className="integration-copy-row">
              <div className="integration-copy-value">
                <small>OpenClaw install command</small>
                <code>{INSTALL_COMMAND}</code>
              </div>
              <button
                type="button"
                className="neutral-action"
                onClick={() => void copyText("install", INSTALL_COMMAND)}
              >
                {copiedKey === "install" ? "Copied" : "Copy command"}
              </button>
            </div>
            {serverOrigin && (
              <div className="integration-copy-row">
                <div className="integration-copy-value">
                  <small>Vauxr server address</small>
                  <code>{serverOrigin}</code>
                </div>
                <button
                  type="button"
                  className="neutral-action"
                  onClick={() => void copyText("origin", serverOrigin)}
                >
                  {copiedKey === "origin" ? "Copied" : "Copy address"}
                </button>
              </div>
            )}
          </div>
          {copyError && <p role="alert">{copyError}</p>}

          <IntegrationEnrollment onStatusChange={() => void load()} />
        </section>

        {/* Step 3: Connected integrations */}
        <section
          aria-label="Step 3: Connected integrations"
          className="integration-step"
        >
          <div className="integration-step-heading">
            <span className="pill integration-step-badge">Step 3</span>
            <h3>Connected integrations</h3>
            {loaded && (
              <span className="pill">
                {pairedAgents.length}{" "}
                {pairedAgents.length === 1 ? "paired" : "paired"}
              </span>
            )}
          </div>
          {lifecycleError && <p role="alert">{lifecycleError}</p>}
          {loaded && pairedAgents.length === 0 && (
            <p>
              No paired external integrations yet. Complete Step 2 above to
              connect an external agent without changing your current default
              route.
            </p>
          )}
          {pairedAgents.length > 0 && (
            <ul className="integration-connected-list">
              {pairedAgents.map((agent) => {
                const isBusy = lifecycleBusyId === agent.id;
                const lastOp = latestOpBySubject.get(agent.id);
                return (
                  <li key={agent.id} className="integration-connected-item">
                    <div className="integration-connected-meta">
                      <div className="integration-connected-title">
                        <strong>{agent.name}</strong>
                        <span className="pill plugin-status-enabled">
                          Paired
                        </span>
                        {agent.active && <span className="pill">Default</span>}
                      </div>
                      <small>
                        <code>{agent.id}</code>
                        {agent.type_label ? ` · ${agent.type_label}` : ""}
                      </small>
                      {lastOp && (
                        <small role="status">
                          Last {lastOp.action}:{" "}
                          {lastOp.state || "outcome unknown"} —{" "}
                          {LIFECYCLE_STATE_HELP[lastOp.state || ""] ||
                            "Check Access & security to refresh status."}
                        </small>
                      )}
                    </div>
                    <div className="integration-connected-actions">
                      <button
                        type="button"
                        className="neutral-action"
                        disabled={isBusy}
                        onClick={() =>
                          void operateIntegrationById("rotate", agent.id, agent.name)
                        }
                      >
                        Rotate key
                      </button>
                      <button
                        type="button"
                        className="neutral-action"
                        disabled={isBusy}
                        onClick={() =>
                          void operateIntegrationById("revoke", agent.id, agent.name)
                        }
                      >
                        Revoke access
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
          <details className="integration-offline-disclosure">
            <summary>Manage offline integration by ID</summary>
            <p>
              The connected list may omit an offline, never-connected, or
              retired integration. Enter its exact retained integration ID;
              display names are not IDs.
            </p>
            <div className="integration-offline-controls">
              <input
                aria-label="Offline integration ID"
                placeholder="int_..."
                value={offlineSubject}
                onChange={(e) => setOfflineSubject(e.target.value)}
              />
              <button
                type="button"
                className="neutral-action"
                disabled={lifecycleBusyId !== null || !offlineSubject.trim()}
                onClick={() =>
                  void operateIntegrationById("rotate", offlineSubject)
                }
              >
                Rotate offline integration
              </button>
              <button
                type="button"
                className="neutral-action"
                disabled={lifecycleBusyId !== null || !offlineSubject.trim()}
                onClick={() =>
                  void operateIntegrationById("revoke", offlineSubject)
                }
              >
                Revoke offline integration
              </button>
            </div>
            {offlineSubject.trim() &&
              latestOpBySubject.get(offlineSubject.trim()) && (
                <small role="status">
                  Last {latestOpBySubject.get(offlineSubject.trim())!.action}:{" "}
                  {latestOpBySubject.get(offlineSubject.trim())!.state ||
                    "outcome unknown"}{" "}
                  —{" "}
                  {LIFECYCLE_STATE_HELP[
                    latestOpBySubject.get(offlineSubject.trim())!.state || ""
                  ] || "Check Access & security to refresh status."}
                </small>
              )}
          </details>
          <p className="integration-footnote">
            Need full retained lifecycle operation history?{" "}
            {onNavigate ? (
              <button
                type="button"
                className="inline-nav-link"
                onClick={() => onNavigate("security")}
              >
                Open Access &amp; security
              </button>
            ) : (
              "Open Settings → Access & security."
            )}{" "}
            Device pairing lives in Devices → + Add Device.
          </p>
        </section>
      </section>
    </div>
  );
}
