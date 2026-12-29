import RefreshButton from "./RefreshButton";
import { useEffect, useState } from "react";
import { jsonResponse, ownerFetch, ownerPost, randomId } from "../auth/api";
import PairingMessages from "./PairingMessages";
interface Pair {
  request_id: string;
  device_id: string;
  kind: string;
  display_name: string;
  status: string;
  expires_at: number;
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
const stateHelp: Record<string, string> = {
  queued: "Queued; may be offline. No replacement saved.",
  pending: "Client observed the request; not proof it is online or saved.",
  delivered: "Delivery attempted; durable save has NOT been acknowledged.",
  acknowledged: "Client acknowledged durable save; predecessor access retired.",
  completed: "Completed after durable-save acknowledgement.",
  expired:
    "Expired. After unacknowledged delivery, re-pair/recover is required.",
  revoked: "Access revoked. Re-pair required; configuration retained.",
};
export default function AccessPanel({
  mode = "all",
  onNavigate,
}: {
  mode?: "all" | "pairing" | "security";
  onNavigate?: (screen: string) => void;
}) {
  const [pairs, setPairs] = useState<Pair[]>([]);
  const [devices, setDevices] = useState<
    { id: string; name: string; state?: string }[]
  >([]);
  const [agents, setAgents] = useState<
    { id: string; name: string; type?: string }[]
  >([]);
  const [operations, setOperations] = useState<Operation[]>(() => {
    try {
      return JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]");
    } catch {
      return [];
    }
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [subject, setSubject] = useState("");
  const [role, setRole] = useState("device");
  const retain = (rows: Operation[]) => {
    sessionStorage.setItem("vauxr-operations", JSON.stringify(rows));
    setOperations(rows);
  };
  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  }
  async function refreshPairs(): Promise<Pair[]> {
    const p = await ownerPost("/api/enrollment/v1/list");
    setPairs(p.requests);
    return p.requests;
  }
  async function refresh() {
    if (mode !== "security") await refreshPairs();
    const d = await jsonResponse(await ownerFetch("/api/devices"));
    setDevices(Array.isArray(d) ? d : d.devices);
    setAgents(await jsonResponse(await ownerFetch("/api/agents")));
    setLoaded(true);
  }
  useEffect(() => {
    void run(refresh);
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
  async function operate(
    action: string,
    selectedRole: string,
    selectedSubject: string,
    retry?: Operation,
  ) {
    if (
      !retry &&
      !confirm(
        `${action} ${selectedRole} ${selectedSubject}? ${action === "rotate" ? "Offline rotation remains queued until the client saves and acknowledges." : "This immediately retires access; settings are preserved."}`,
      )
    )
      return;
    const op = retry || {
      operation_id: randomId(),
      role: selectedRole,
      subject: selectedSubject,
      action,
    };
    const rows = retry ? operations : [...operations, op];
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
  }
  return (
    <div className="auth-panel card space-y-4 p-5">
      <h2>
        {mode === "pairing"
          ? "Add Device"
          : mode === "security"
            ? "Access & security"
            : "Pairing and access"}
      </h2>
      {mode !== "security" && (
        <>
          <p>
            Hold the speaker's Action button to enter pairing mode, then press
            it briefly to hear the code. Press again whenever you need to hear
            it again. Refresh, identify its request, and enter the code once to
            approve pairing. Names are untrusted and may repeat. No hardware
            credentials are displayed here.
          </p>
          <PairingMessages />
        </>
      )}
      <RefreshButton label={mode === "security" ? "Refresh identities" : "Refresh pairing and identities"} busy={busy} onClick={() => run(refresh)} />
      {busy && <p role="status">Loading or submitting access request…</p>}
      {error && (
        <>
          <p role="alert">{error}</p>
          <p>
            Refresh status before retrying; a lost response does not prove
            failure.
          </p>
        </>
      )}
      {mode !== "security" &&
        loaded &&
        !pairs.some((p) => p.kind === "physical") && (
          <p>No physical pairing requests.</p>
        )}
      {mode !== "security" &&
        pairs
          .filter((p) => p.kind === "physical")
          .map((p) => (
            <PairRow
              key={p.request_id}
              pair={p}
              busy={busy}
              act={(action, code) =>
                run(async () => {
                  try {
                    if (action === "approve") {
                      // A previous request may have committed even if its response
                      // was lost. Reconcile before deciding whether to initiate.
                      const current = (await refreshPairs()).find(
                        (pair) => pair.request_id === p.request_id,
                      );
                      if (current?.status === "ready") {
                        await ownerPost("/api/enrollment/v1/initiate", {
                          request_id: p.request_id,
                          code,
                        });
                      }
                    }
                    await ownerPost(`/api/enrollment/v1/${action}`, {
                      request_id: p.request_id,
                      ...(code ? { code } : {}),
                    });
                  } catch (error) {
                    // Keep the original action error if the status refresh also
                    // fails. The next click will fetch fresh status before acting.
                    await refreshPairs().catch(() => {});
                    throw error;
                  }
                  await refresh();
                })
              }
            />
          ))}
      {mode !== "pairing" && (
        <>
          <h3>Device credentials</h3>
          {loaded && devices.length === 0 && (
            <p>
              No devices reported. Use a retained exact ID below for an offline
              identity.
            </p>
          )}
          {devices.map((d) => (
            <div key={d.id}>
              <span>
                {d.name} — {d.id} — {d.state || "connectivity unknown"}{" "}
              </span>
              {["rotate", "revoke", "recover"].map((a) => (
                <button
                  className="m-2"
                  disabled={busy}
                  key={a}
                  onClick={() => run(() => operate(a, "device", d.id))}
                >
                  {a} device
                </button>
              ))}
            </div>
          ))}
          <h3>Integration credentials</h3>
          <p>
            Pair new external runtimes in{" "}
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
            . Rotate or revoke existing integration access below using lifecycle
            v1; agent tokens are never revealed here.
          </p>
          {agents
            .filter(
              (agent) =>
                agent.id !== "openclaw-direct" &&
                (!agent.type || agent.type === "openclaw"),
            )
            .map((c) => (
              <div key={c.id}>
                {c.name} — {c.id}
                {["rotate", "revoke"].map((a) => (
                  <button
                    className="m-2"
                    disabled={busy}
                    key={a}
                    onClick={() => run(() => operate(a, "integration", c.id))}
                  >
                    {a} integration
                  </button>
                ))}
              </div>
            ))}
          <details>
            <summary>Known offline identity</summary>
            <p>
              The device list may omit a never-connected or retired client.
              Enter its exact retained subject ID; display names are not IDs.
            </p>
            <select
              aria-label="Identity role"
              value={role}
              onChange={(e) => setRole(e.target.value)}
            >
              <option>device</option>
              <option>integration</option>
            </select>
            <input
              aria-label="Subject ID"
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
            />
            {[
              "rotate",
              "revoke",
              ...(role === "device" ? ["recover"] : []),
            ].map((a) => (
              <button
                key={a}
                disabled={busy || !subject}
                onClick={() => run(() => operate(a, role, subject))}
              >
                {a} known identity
              </button>
            ))}
          </details>
          <h3>Retained operations in this tab</h3>
          <p>
            Refresh status after errors or lost replies; retry uses the same
            operation ID. No automatic retry can claim completion. Recovery
            grants last five minutes; offline rotations expire after 24 hours,
            and delivery starts a maximum five-minute save deadline.
          </p>
          {operations.length === 0 && (
            <p>No retained operations in this tab.</p>
          )}
          {operations.map((op) => (
            <div
              key={op.operation_id}
              className="border-t border-white/10 py-3"
            >
              <p>
                {op.role} {op.subject}: {op.action} —{" "}
                {op.state || "outcome unknown"}
              </p>
              <p>
                {stateHelp[op.state || ""] ||
                  "Outcome unknown. Refresh status using this operation ID; no save acknowledgement has been confirmed."}
              </p>
              <small>
                {op.operation_id}
                {op.expires_at
                  ? ` · expires ${new Date(op.expires_at * 1000).toLocaleString()}`
                  : ""}
                {op.overlap_until
                  ? ` · save deadline ${new Date(op.overlap_until * 1000).toLocaleString()}`
                  : ""}
              </small>
              <div>
                <RefreshButton label="Refresh status"
                  busy={busy}
                  onClick={() =>
                    run(async () => {
                      const result = await ownerPost(
                        "/api/lifecycle/v1/status",
                        {
                          operation_id: op.operation_id,
                        },
                      );
                      retain(
                        operations.map((o) =>
                          o.operation_id === op.operation_id
                            ? { ...o, ...result }
                            : o,
                        ),
                      );
                    })
                  }
                />{" "}
                <button
                  disabled={busy}
                  onClick={() =>
                    run(() => operate(op.action, op.role, op.subject, op))
                  }
                >
                  Retry same operation
                </button>
              </div>
            </div>
          ))}
        </>
      )}
    </div>
  );
}
function PairRow({
  pair: p,
  busy,
  act,
}: {
  pair: Pair;
  busy: boolean;
  act: (action: string, code?: string) => void;
}) {
  const [code, setCode] = useState("");
  const [physical, setPhysical] = useState(false);
  const expired = p.expires_at <= Date.now() / 1000;
  return (
    <div className="border-t border-white/10 py-3">
      <p>
        {p.display_name} — {p.device_id}
      </p>
      <small>
        Request {p.request_id} · {expired ? "expired" : p.status} · expires{" "}
        {new Date(p.expires_at * 1000).toLocaleTimeString()}
      </small>
      {!expired && ["ready", "initiated"].includes(p.status) && (
        <>
          <label className="block">
            Spoken four-digit code
            <input
              inputMode="numeric"
              autoComplete="off"
              maxLength={4}
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </label>
          <label className="block">
            <input
              type="checkbox"
              checked={physical}
              onChange={(e) => setPhysical(e.target.checked)}
            />
            I opened the intended speaker's physical window and heard this code
            from it.
          </label>
          <button
            disabled={busy || !physical || !/^[0-9]{4}$/.test(code)}
            onClick={() => {
              act("approve", code);
              setCode("");
              setPhysical(false);
            }}
          >
            Approve matching speaker
          </button>
        </>
      )}
      {!expired &&
        ["challenge", "ready", "initiated", "approved"].includes(p.status) && (
          <button disabled={busy} onClick={() => act("deny")}>
            Deny request
          </button>
        )}
      {p.status === "consumed" && (
        <p>
          Credential consumed by client; this does not prove installation or
          physical connection.
        </p>
      )}
    </div>
  );
}
