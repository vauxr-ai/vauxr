import { useCallback, useEffect, useState, type RefObject } from "react";
import Modal from "./Modal";
import RefreshButton from "./RefreshButton";
import { ownerPost } from "../auth/api";

export interface PairingRequest {
  request_id: string;
  device_id: string;
  kind: string;
  display_name: string;
  status: string;
  expires_at: number;
}

interface AddDeviceModalProps {
  returnFocus: RefObject<HTMLElement>;
  onClose: () => void;
  onPaired?: () => void;
}

const STEPS = [
  { num: 1, label: "Prepare" },
  { num: 2, label: "Verify code" },
  { num: 3, label: "Paired" },
] as const;

export default function AddDeviceModal({
  returnFocus,
  onClose,
  onPaired,
}: AddDeviceModalProps) {
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [pairs, setPairs] = useState<PairingRequest[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [code, setCode] = useState("");
  const [physical, setPhysical] = useState(false);
  const [pairedDevice, setPairedDevice] = useState<PairingRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");

  const refreshPairs = useCallback(async (): Promise<PairingRequest[]> => {
    const res = await ownerPost("/api/enrollment/v1/list");
    const list: PairingRequest[] = (res.requests ?? []).filter(
      (p: PairingRequest) => p.kind === "physical",
    );
    setPairs(list);
    setLoaded(true);
    return list;
  }, []);

  const run = useCallback(async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void run(async () => {
      const list = await refreshPairs();
      const firstActionable = list.find(
        (p) =>
          p.expires_at > Date.now() / 1000 &&
          ["ready", "initiated"].includes(p.status),
      );
      if (firstActionable) setSelectedId(firstActionable.request_id);
      else if (list[0]) setSelectedId(list[0].request_id);
    });
  }, [refreshPairs, run]);

  const selected =
    pairs.find((p) => p.request_id === selectedId) ?? pairs[0] ?? null;
  const selectedExpired = selected
    ? selected.expires_at <= Date.now() / 1000
    : false;
  const canApproveSelected =
    !!selected &&
    !selectedExpired &&
    ["ready", "initiated"].includes(selected.status);
  const canDenySelected =
    !!selected &&
    !selectedExpired &&
    ["challenge", "ready", "initiated", "approved"].includes(selected.status);

  const handleRefresh = () =>
    void run(async () => {
      const list = await refreshPairs();
      if (!list.some((p) => p.request_id === selectedId)) {
        const next =
          list.find(
            (p) =>
              p.expires_at > Date.now() / 1000 &&
              ["ready", "initiated"].includes(p.status),
          ) ?? list[0];
        setSelectedId(next?.request_id ?? "");
      }
    });

  const handleApprove = () => {
    if (!selected) return;
    const target = selected;
    const submittedCode = code;
    setCode("");
    setPhysical(false);
    void run(async () => {
      try {
        // Reconcile before initiating: a previous request may have committed even if its response was lost.
        const fresh = await refreshPairs();
        const current = fresh.find((p) => p.request_id === target.request_id);
        if (current?.status === "ready") {
          await ownerPost("/api/enrollment/v1/initiate", {
            request_id: target.request_id,
            code: submittedCode,
          });
        }
        await ownerPost("/api/enrollment/v1/approve", {
          request_id: target.request_id,
          code: submittedCode,
        });
      } catch (err) {
        await refreshPairs().catch(() => {});
        throw err;
      }
      await refreshPairs().catch(() => {});
      setPairedDevice(target);
      setStep(3);
      onPaired?.();
    });
  };

  const handleDeny = () => {
    if (!selected) return;
    const target = selected;
    setCode("");
    setPhysical(false);
    void run(async () => {
      try {
        await ownerPost("/api/enrollment/v1/deny", {
          request_id: target.request_id,
        });
      } catch (err) {
        await refreshPairs().catch(() => {});
        throw err;
      }
      const remaining = await refreshPairs();
      if (!remaining.some((p) => p.request_id === selectedId)) {
        setSelectedId(remaining[0]?.request_id ?? "");
      }
      if (remaining.length === 0) setStep(1);
    });
  };

  return (
    <Modal
      title="Add Device"
      className="add-device-modal"
      onClose={onClose}
      returnFocus={returnFocus}
    >
      <ol className="add-device-steps" aria-label="Device setup steps">
        {STEPS.map((item) => {
          const state =
            step === item.num
              ? "current"
              : step > item.num
                ? "done"
                : "upcoming";
          return (
            <li
              key={item.num}
              data-state={state}
              aria-current={step === item.num ? "step" : undefined}
            >
              <span className="add-device-step-badge" aria-hidden="true">
                {item.num}
              </span>
              <span>{item.label}</span>
            </li>
          );
        })}
      </ol>

      {error && (
        <div className="add-device-error" role="alert">
          <p>{error}</p>
          <p className="device-muted">
            Refresh status before retrying; a lost response does not prove
            failure.
          </p>
        </div>
      )}

      {step === 1 && (
        <section className="add-device-step-panel" aria-label="Step 1: Prepare speaker">
          <p>
            Hold the speaker&apos;s Action button to enter pairing mode, then
            press it briefly to hear the spoken four-digit code. Press again
            anytime to repeat it.
          </p>
          <div className="add-device-toolbar">
            <RefreshButton
              label="Refresh pairing requests"
              busy={busy}
              onClick={handleRefresh}
            />
            <span className="device-muted" role="status">
              {busy
                ? "Checking for pairing requests…"
                : !loaded
                  ? "Ready to check for pairing requests."
                  : pairs.length === 0
                    ? "No physical pairing requests found yet."
                    : `${pairs.length} physical pairing ${pairs.length === 1 ? "request" : "requests"} found.`}
            </span>
          </div>
          {loaded && pairs.length > 0 && (
            <ul className="add-device-request-list">
              {pairs.map((p) => {
                const expired = p.expires_at <= Date.now() / 1000;
                const isSelected = selected?.request_id === p.request_id;
                return (
                  <li key={p.request_id}>
                    <button
                      type="button"
                      className="add-device-request-choice"
                      data-selected={isSelected ? "true" : "false"}
                      aria-pressed={isSelected}
                      onClick={() => {
                        setSelectedId(p.request_id);
                        setError("");
                      }}
                    >
                      <strong>
                        {p.display_name} — {p.device_id}
                      </strong>
                      <small>
                        Request {p.request_id} · {expired ? "expired" : p.status}{" "}
                        · expires{" "}
                        {new Date(p.expires_at * 1000).toLocaleTimeString()}
                      </small>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          <p className="device-muted">
            Names are untrusted and may repeat. No hardware credentials are
            displayed here.
          </p>
          <div className="modal-actions">
            <button type="button" onClick={onClose}>
              Cancel
            </button>
            <button
              type="button"
              className="button-primary"
              disabled={busy || !selected}
              onClick={() => {
                setError("");
                setStep(2);
              }}
            >
              Continue
            </button>
          </div>
        </section>
      )}

      {step === 2 && (
        <section className="add-device-step-panel" aria-label="Step 2: Verify spoken code">
          <div className="add-device-toolbar">
            <RefreshButton
              label="Refresh pairing requests"
              busy={busy}
              onClick={handleRefresh}
            />
            {pairs.length > 1 && (
              <label className="add-device-select-label">
                Pairing request
                <select
                  aria-label="Pairing request"
                  value={selected?.request_id ?? ""}
                  disabled={busy}
                  onChange={(e) => {
                    setSelectedId(e.target.value);
                    setCode("");
                    setPhysical(false);
                    setError("");
                  }}
                >
                  {pairs.map((p) => (
                    <option key={p.request_id} value={p.request_id}>
                      {p.display_name} ({p.device_id})
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>

          {!selected ? (
            <p className="device-muted">No physical pairing requests.</p>
          ) : (
            <div className="add-device-selected-card">
              <p className="add-device-selected-title">
                {selected.display_name} — {selected.device_id}
              </p>
              <small>
                Request {selected.request_id} ·{" "}
                {selectedExpired ? "expired" : selected.status} · expires{" "}
                {new Date(selected.expires_at * 1000).toLocaleTimeString()}
              </small>

              {canApproveSelected && (
                <div className="add-device-verify-fields">
                  <label>
                    Spoken four-digit code
                    <input
                      inputMode="numeric"
                      autoComplete="off"
                      maxLength={4}
                      value={code}
                      disabled={busy}
                      onChange={(e) => setCode(e.target.value)}
                    />
                  </label>
                  <label className="add-device-confirm-check">
                    <input
                      type="checkbox"
                      checked={physical}
                      disabled={busy}
                      onChange={(e) => setPhysical(e.target.checked)}
                    />
                    <span>
                      I opened the intended speaker&apos;s physical window and
                      heard this code from it.
                    </span>
                  </label>
                </div>
              )}

              {selected.status === "consumed" && (
                <p className="device-muted">
                  Credential consumed by client; this does not prove
                  installation or physical connection.
                </p>
              )}
            </div>
          )}

          <div className="modal-actions">
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setError("");
                setStep(1);
              }}
            >
              Back
            </button>
            {canDenySelected && (
              <button type="button" disabled={busy} onClick={handleDeny}>
                Deny request
              </button>
            )}
            {canApproveSelected && (
              <button
                type="button"
                className="button-primary"
                disabled={busy || !physical || !/^[0-9]{4}$/.test(code)}
                onClick={handleApprove}
              >
                Approve matching speaker
              </button>
            )}
          </div>
        </section>
      )}

      {step === 3 && (
        <section className="add-device-step-panel" aria-label="Step 3: Device paired">
          <p>
            <strong>
              {pairedDevice?.display_name || pairedDevice?.device_id || "Device"}
            </strong>{" "}
            pairing was approved.
          </p>
          <p className="device-muted">
            Once the speaker finishes saving its credential and connects, it
            will appear in your Devices list where you can configure agents and
            voice settings.
          </p>
          <div className="modal-actions">
            <button type="button" className="button-primary" onClick={onClose}>
              Done
            </button>
          </div>
        </section>
      )}
    </Modal>
  );
}
