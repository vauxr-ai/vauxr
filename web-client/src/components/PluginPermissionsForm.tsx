import { useEffect, useState } from "react";

export type CapabilityRequest = {
  id: "webhooks.invoke" | "client.actions";
  reason: string;
  scope_kind: "webhook_allowlist" | "client_action_allowlist";
};

export type WebhookOption = {
  id: string;
  name: string;
};

export type ClientActionOption = {
  name: string;
  description?: string;
};

const CAPABILITY_TITLES: Record<string, string> = {
  "client.actions": "Client actions",
  "webhooks.invoke": "Named webhooks",
};

function grantsEqual(
  a: Record<string, string[]>,
  b: Record<string, string[]>,
  ids: string[],
): boolean {
  for (const id of ids) {
    const left = [...(a[id] ?? [])].sort();
    const right = [...(b[id] ?? [])].sort();
    if (left.length !== right.length) return false;
    for (let i = 0; i < left.length; i++) {
      if (left[i] !== right[i]) return false;
    }
  }
  return true;
}

export default function PluginPermissionsForm({
  pluginId,
  pluginName,
  requests,
  grants,
  webhooks = [],
  clientActions = [],
  busy,
  onDirty,
  onSave,
}: {
  pluginId: string;
  pluginName: string;
  requests: CapabilityRequest[];
  grants: Record<string, string[]>;
  webhooks?: WebhookOption[];
  clientActions?: ClientActionOption[];
  busy: boolean;
  onDirty?: () => void;
  onSave: (grants: Record<string, string[]>) => Promise<void>;
}) {
  const [draft, setDraft] = useState<Record<string, string[]>>(() => {
    const init: Record<string, string[]> = {};
    for (const req of requests) {
      init[req.id] = [...(grants[req.id] ?? [])];
    }
    return init;
  });

  useEffect(() => {
    const next: Record<string, string[]> = {};
    for (const req of requests) {
      next[req.id] = [...(grants[req.id] ?? [])];
    }
    setDraft(next);
  }, [grants, requests]);

  const requestIds = requests.map((r) => r.id);
  const dirty = !grantsEqual(draft, grants, requestIds);

  function updateCapability(capId: string, nextValues: string[]) {
    setDraft((prev) => ({ ...prev, [capId]: nextValues }));
    onDirty?.();
  }

  function toggleItem(capId: string, item: string, checked: boolean) {
    const current = draft[capId] ?? [];
    const next = checked
      ? current.includes(item)
        ? current
        : [...current, item]
      : current.filter((v) => v !== item);
    updateCapability(capId, next);
  }

  return (
    <form
      className="settings-stack"
      aria-label={`${pluginName} permissions`}
      onSubmit={(e) => {
        e.preventDefault();
        void onSave(draft);
      }}
    >
      <h4>Permissions</h4>
      {requests.map((req) => {
        const selected = draft[req.id] ?? [];
        const title = CAPABILITY_TITLES[req.id] ?? req.id;

        if (req.scope_kind === "client_action_allowlist") {
          const allowAll = selected.includes("*");
          const knownMap = new Map<string, string>();
          for (const action of clientActions) {
            knownMap.set(action.name, action.description ?? "");
          }
          for (const name of selected) {
            if (name !== "*" && !knownMap.has(name)) {
              knownMap.set(name, "");
            }
          }
          const knownActions = Array.from(knownMap.entries());

          return (
            <fieldset
              key={`${pluginId}-${req.id}`}
              className="settings-stack"
              disabled={busy}
            >
              <legend>{title}</legend>
              <p>{req.reason}</p>
              <label className="check-field">
                <input
                  type="checkbox"
                  checked={allowAll}
                  onChange={(e) =>
                    updateCapability(req.id, e.target.checked ? ["*"] : [])
                  }
                />
                <span>Allow all client-declared actions</span>
              </label>
              {!allowAll && knownActions.length === 0 && (
                <p>
                  No client actions are currently advertised by connected
                  devices.
                </p>
              )}
              {!allowAll &&
                knownActions.map(([actionName, description]) => (
                  <label key={actionName} className="check-field">
                    <input
                      type="checkbox"
                      checked={selected.includes(actionName)}
                      onChange={(e) =>
                        toggleItem(req.id, actionName, e.target.checked)
                      }
                    />
                    <span>
                      <code>{actionName}</code>
                      {description ? ` — ${description}` : ""}
                    </span>
                  </label>
                ))}
            </fieldset>
          );
        }

        return (
          <fieldset
            key={`${pluginId}-${req.id}`}
            className="settings-stack"
            disabled={busy}
          >
            <legend>{title}</legend>
            <p>{req.reason}</p>
            {webhooks.length === 0 ? (
              <p>
                No named webhooks configured yet. Add webhooks in Settings →
                Webhooks to grant access.
              </p>
            ) : (
              webhooks.map((hook) => (
                <label key={hook.id} className="check-field">
                  <input
                    type="checkbox"
                    checked={selected.includes(hook.id)}
                    onChange={(e) =>
                      toggleItem(req.id, hook.id, e.target.checked)
                    }
                  />
                  <span>{hook.name}</span>
                </label>
              ))
            )}
          </fieldset>
        );
      })}
      <div>
        <button type="submit" disabled={busy || !dirty}>
          Save permissions
        </button>
      </div>
    </form>
  );
}
