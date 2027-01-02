import { useCallback, useEffect, useState } from "react";
import RefreshButton from "./RefreshButton";
import { ApiError, ownerPost, randomId } from "../auth/api";

export interface LifecycleOperation {
  operation_id: string;
  role: string;
  subject: string;
  action: string;
  state?: string;
  expires_at?: number;
  overlap_until?: number;
}

export const LIFECYCLE_STATE_HELP: Record<string, string> = {
  queued: "Queued; may be offline. No replacement saved.",
  pending: "Client observed the request; not proof it is online or saved.",
  delivered: "Delivery attempted; durable save has NOT been acknowledged.",
  acknowledged: "Client acknowledged durable save; predecessor access retired.",
  completed: "Completed after durable-save acknowledgement.",
  expired:
    "Expired. After unacknowledged delivery, re-pair/recover is required.",
  revoked: "Access revoked. Re-pair required; configuration retained.",
};

function readOperations(): LifecycleOperation[] {
  try {
    return JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]");
  } catch {
    return [];
  }
}

export function useDeviceLifecycle(options?: { onSettled?: () => void }) {
  const onSettled = options?.onSettled;
  const [operations, setOperations] = useState<LifecycleOperation[]>(readOperations);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const retain = useCallback((rows: LifecycleOperation[]) => {
    sessionStorage.setItem("vauxr-operations", JSON.stringify(rows));
    setOperations(rows);
    window.dispatchEvent(new Event("lifecycle-operation"));
  }, []);

  useEffect(() => {
    const changed = () => {
      try {
        setOperations(
          JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]"),
        );
      } catch {
        setError("Cannot read retained lifecycle operations.");
      }
    };
    window.addEventListener("lifecycle-operation", changed);
    return () => window.removeEventListener("lifecycle-operation", changed);
  }, []);

  const run = useCallback(async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  }, []);

  const operate = useCallback(
    (
      action: string,
      selectedRole: string,
      selectedSubject: string,
      retry?: LifecycleOperation,
    ) =>
      run(async () => {
        if (
          !retry &&
          !confirm(
            `${action} ${selectedRole} ${selectedSubject}? ${action === "rotate" ? "Offline rotation remains queued until the client saves and acknowledges." : "This immediately retires access; settings are preserved."}`,
          )
        ) {
          return;
        }
        const op: LifecycleOperation = retry || {
          operation_id: randomId(),
          role: selectedRole,
          subject: selectedSubject,
          action,
        };
        const current = readOperations();
        const rows = retry ? current : [...current, op];
        retain(rows);
        const result = await ownerPost(`/api/lifecycle/v1/${action}`, {
          operation_id: op.operation_id,
          role: op.role,
          subject: op.subject,
        });
        retain(
          rows.map((row) =>
            row.operation_id === op.operation_id ? { ...row, ...result } : row,
          ),
        );
        onSettled?.();
      }),
    [onSettled, retain, run],
  );

  const refreshOperationStatus = useCallback(
    (operationId: string) =>
      run(async () => {
        try {
          const result = await ownerPost("/api/lifecycle/v1/status", {
            operation_id: operationId,
          });
          const current = readOperations();
          retain(
            current.map((row) =>
              row.operation_id === operationId ? { ...row, ...result } : row,
            ),
          );
          onSettled?.();
        } catch (err) {
          if (err instanceof ApiError && err.status === 404) {
            const next = readOperations().filter(
              (row) => row.operation_id !== operationId,
            );
            retain(next);
            setError("");
            return;
          }
          throw err;
        }
      }),
    [onSettled, retain, run],
  );

  const dismissOperation = useCallback(
    (operationId: string) => {
      const next = readOperations().filter(
        (row) => row.operation_id !== operationId,
      );
      retain(next);
      if (next.length === 0) {
        setError("");
      }
    },
    [retain],
  );

  return {
    operations,
    busy,
    error,
    operate,
    refreshOperationStatus,
    dismissOperation,
  };
}

export function DeviceCredentialControls({
  deviceId,
  busy,
  onOperate,
}: {
  deviceId: string;
  busy: boolean;
  onOperate: (action: string, role: string, subject: string) => void;
}) {
  return (
    <section
      className="device-section space-y-3"
      aria-label="Device credentials"
    >
      <h3>Device credentials</h3>
      <p className="device-muted">
        Rotate, revoke, or issue a short-lived recovery grant for{" "}
        <code>{deviceId}</code>. Offline rotations remain queued until saved and
        acknowledged.
      </p>
      <div className="device-credential-actions">
        {(["rotate", "revoke", "recover"] as const).map((action) => (
          <button
            key={action}
            type="button"
            className="neutral-action"
            disabled={busy}
            onClick={() => onOperate(action, "device", deviceId)}
          >
            {action} device
          </button>
        ))}
      </div>
    </section>
  );
}

export function CredentialUpdatesBox({
  operations,
  busy,
  error,
  onOperate,
  onRefreshStatus,
  onDismiss,
}: {
  operations: LifecycleOperation[];
  busy: boolean;
  error: string;
  onOperate: (
    action: string,
    role: string,
    subject: string,
    retry?: LifecycleOperation,
  ) => void;
  onRefreshStatus: (operationId: string) => void;
  onDismiss?: (operationId: string) => void;
}) {
  if (operations.length === 0 && !busy && !error) {
    return null;
  }

  return (
    <section
      className="device-credential-infobox"
      aria-label="Credential updates"
    >
      <div className="device-credential-infobox-header">
        <h3>
          Credential updates
          {operations.length > 0 ? ` (${operations.length})` : ""}
        </h3>
        {busy && (
          <span role="status" className="device-muted">
            Submitting credential request…
          </span>
        )}
      </div>
      {error && (
        <div className="device-lifecycle-error" role="alert">
          <p>{error}</p>
        </div>
      )}
      {operations.length > 0 && (
        <>
          <p className="device-muted">
            Pending device credential updates. Check status, retry, or dismiss
            expired ones.
          </p>
          <ul className="device-operations-list">
            {operations.map((op) => (
              <li key={op.operation_id} className="device-operation-row">
                <p>
                  {op.role} <code>{op.subject}</code>: {op.action} —{" "}
                  {op.state || "status unknown"}
                </p>
                <p className="device-muted">
                  {LIFECYCLE_STATE_HELP[op.state || ""] ||
                    "Status unknown — check status, retry, or dismiss."}
                </p>
                <small className="device-muted">
                  {op.operation_id}
                  {op.expires_at
                    ? ` · expires ${new Date(op.expires_at * 1000).toLocaleString()}`
                    : ""}
                  {op.overlap_until
                    ? ` · save deadline ${new Date(op.overlap_until * 1000).toLocaleString()}`
                    : ""}
                </small>
                <div className="device-operation-actions">
                  <RefreshButton
                    label="Refresh status"
                    busy={busy}
                    onClick={() => onRefreshStatus(op.operation_id)}
                  />
                  <button
                    type="button"
                    className="neutral-action"
                    disabled={busy}
                    onClick={() =>
                      onOperate(op.action, op.role, op.subject, op)
                    }
                  >
                    Retry same operation
                  </button>
                  {onDismiss && (
                    <button
                      type="button"
                      className="neutral-action"
                      disabled={busy}
                      onClick={() => onDismiss(op.operation_id)}
                    >
                      Dismiss
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
