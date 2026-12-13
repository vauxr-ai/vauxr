import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { jsonResponse, ownerFetch, ownerPost, setCsrf } from "./api";
import { retireBrowser } from "./browser";
import Icon from "../components/Icon";
import LoadingIndicator from "../components/LoadingIndicator";
import "./OwnerGate.css";

const SETUP_GUIDE_URL = "https://vauxr.ai/docs/start";

const OwnerActions = createContext<{
  logout: () => void;
  busy: boolean;
  error: string;
}>({ logout: () => {}, busy: false, error: "" });
export const useOwnerActions = () => useContext(OwnerActions);

function CopyButton({
  value,
  label,
}: {
  value: string;
  label: string;
}) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timerRef.current), []);

  const handleCopy = async () => {
    try {
      await navigator.clipboard?.writeText(value);
      setCopied(true);
      clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 1800);
    } catch {
      /* clipboard may be unavailable on non-secure origins */
    }
  };

  return (
    <button
      type="button"
      className="owner-copy-btn"
      aria-label={label}
      onClick={() => void handleCopy()}
    >
      <Icon name="copy" size={14} />
      <span>{copied ? "Copied" : "Copy"}</span>
    </button>
  );
}

function CommandBlock({ command }: { command: string }) {
  return (
    <div className="owner-command-block">
      <code className="owner-command-code">{command}</code>
      <CopyButton value={command} label={`Copy ${command} command`} />
    </div>
  );
}

export default function OwnerGate({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<{
    state: string;
    environment_managed: boolean;
  }>();
  const [initializing, setInitializing] = useState(true);
  const [loggedIn, setLoggedIn] = useState(false);
  const loggedInRef = useRef(loggedIn);
  loggedInRef.current = loggedIn;
  const [secret, setSecret] = useState("");
  const [recoveryCode, setRecoveryCode] = useState("");
  const [showRecovery, setShowRecovery] = useState(false);
  const [pending, setPending] = useState<{
    operator_token: string;
    save_acknowledgement: string;
  }>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // Logout/expiry and newer actions invalidate every earlier auth completion.
  const generation = useRef(0);

  const refresh = async (attempt = ++generation.current) => {
    const statusPromise = ownerFetch("/api/auth/status");
    const sessionPromise = ownerFetch("/api/auth/session");
    const [statusRes, sessionRes] = await Promise.all([
      statusPromise,
      sessionPromise,
    ]);
    const nextStatus = await jsonResponse(statusRes);
    setStatus(nextStatus);
    if (attempt !== generation.current) return;
    if (sessionRes.ok) {
      const session = await sessionRes.json();
      if (attempt !== generation.current) return;
      setCsrf(session.csrf_token);
      setLoggedIn(true);
    }
  };

  useEffect(() => {
    let active = true;
    const attempt = ++generation.current;
    void refresh(attempt)
      .catch((err) => {
        if (!active || attempt !== generation.current) return;
        console.error(
          `[vauxr] Owner auth status check failed: ${err instanceof Error ? err.message : String(err)}`,
        );
        setError(
          "Cannot reach the configured owner origin. Check the server address and try again.",
        );
      })
      .finally(() => {
        if (active) setInitializing(false);
      });
    const expire = () => {
      if (loggedInRef.current) {
        console.warn(
          "[vauxr] Owner session expired; signed out and stopped browser voice.",
        );
      }
      generation.current++;
      loggedInRef.current = false;
      setLoggedIn(false);
      setCsrf("");
      setSecret("");
      setRecoveryCode("");
      setPending(undefined);
      window.dispatchEvent(new Event("voice-stop"));
    };
    const channel = new BroadcastChannel("vauxr-owner");
    channel.onmessage = expire;
    window.addEventListener("owner-expired", expire);
    const timer = setInterval(() => {
      if (!loggedInRef.current) return;
      void ownerFetch("/api/auth/session").catch(() => {
        /* network loss is not proof of logout */
      });
    }, 60000);
    return () => {
      active = false;
      generation.current++;
      channel.close();
      clearInterval(timer);
      window.removeEventListener("owner-expired", expire);
    };
  }, []);

  async function run(action: (attempt: number) => Promise<void>) {
    const attempt = ++generation.current;
    setBusy(true);
    setError("");
    try {
      await action(attempt);
    } catch (e) {
      if (attempt !== generation.current) return;
      console.error(
        `[vauxr] Owner auth action failed: ${e instanceof Error ? e.message : "Request failed."}`,
      );
      setError(e instanceof Error ? e.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  }

  const logout = () =>
    run(async () => {
      window.dispatchEvent(new Event("voice-stop"));
      // Retire this profile's scoped device before ending the authority needed to revoke it.
      await retireBrowser();
      await ownerPost("/api/auth/logout");
      setCsrf("");
      setLoggedIn(false);
      setSecret("");
      setRecoveryCode("");
      setShowRecovery(false);
      setPending(undefined);
      const channel = new BroadcastChannel("vauxr-owner");
      channel.postMessage("logout");
      channel.close();
    });

  const submitClaim = (codeValue: string, clear: () => void) =>
    run(async (attempt) => {
      const code = codeValue.trim();
      clear();
      const nextPending = await ownerPost("/api/auth/claim", { code });
      if (attempt !== generation.current) return;
      setShowRecovery(false);
      setPending(nextPending);
    });

  const handleUnclaimedSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!secret.trim() || busy) return;
    void submitClaim(secret, () => setSecret(""));
  };

  const handleRecoverySubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!recoveryCode.trim() || busy) return;
    void submitClaim(recoveryCode, () => setRecoveryCode(""));
  };

  const handleLoginSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!secret.trim() || busy) return;
    void run(async (attempt) => {
      const token = secret.trim();
      setSecret("");
      const session = await ownerPost("/api/auth/login", {
        operator_token: token,
      });
      if (attempt !== generation.current) return;
      setCsrf(session.csrf_token);
      setLoggedIn(true);
    });
  };

  const handleConfirmSaved = () => {
    if (!pending) return;
    const acknowledgement = pending.save_acknowledgement;
    void run(async (attempt) => {
      await ownerPost("/api/auth/save", {
        save_acknowledgement: acknowledgement,
        saved: true,
      });
      if (attempt !== generation.current) return;
      setPending(undefined);
      setSecret("");
      setRecoveryCode("");
      setShowRecovery(false);
      await refresh(attempt);
    });
  };

  if (loggedIn)
    return (
      <OwnerActions.Provider value={{ logout, busy, error }}>
        {children}
      </OwnerActions.Provider>
    );

  if (initializing) {
    return <div className="owner-gate-boot" aria-busy="true" />;
  }

  const isUnclaimed = status?.state === "unclaimed";
  const isRecovery = status?.state === "recovery";
  const isEnvironmentManaged = Boolean(status?.environment_managed);

  return (
    <div className="owner-gate-shell">
      <section className="owner-gate-frame" aria-label="Vauxr owner access">
        <div className="owner-gate-art" aria-hidden="true">
          <picture>
            <source
              media="(min-width: 900px)"
              srcSet="/owner-marianne-portrait.webp"
            />
            <img
              src="/owner-marianne.webp"
              alt=""
              className="owner-gate-art-img"
            />
          </picture>
          <div className="owner-gate-art-scrim" />
        </div>

        <div className="owner-gate-body">
          <header className="owner-gate-brand-row">
            <div className="owner-gate-brand">
              <span className="owner-gate-logo" aria-hidden="true">
                <Icon name="logo" size={20} />
              </span>
              <span className="owner-gate-wordmark">Vauxr</span>
            </div>
            <a
              className="owner-guide-link"
              href={SETUP_GUIDE_URL}
              target="_blank"
              rel="noreferrer"
            >
              Setup guide
              <span aria-hidden="true">↗</span>
              <span className="sr-only"> (opens in a new tab)</span>
            </a>
          </header>

          {location.protocol === "http:" && (
            <details className="owner-http-notice">
              <summary className="owner-http-summary">
                <span className="owner-http-dot" aria-hidden="true" />
                <span>Local HTTP connection</span>
                <span className="owner-http-cue">Details</span>
              </summary>
              <p className="owner-http-detail">
                Traffic over HTTP is unencrypted on your LAN. For remote or
                untrusted networks, configure trusted HTTPS/WSS—never bypass
                certificate warnings.
              </p>
            </details>
          )}

          {error && (
            <p className="owner-error" role="alert">
              {error}
            </p>
          )}

          {!status ? (
            error ? (
              <button
                type="button"
                className="owner-secondary-button"
                disabled={busy}
                onClick={() => void run((attempt) => refresh(attempt))}
              >
                Retry connection
              </button>
            ) : (
              <div className="owner-loading">
                <LoadingIndicator label="Checking owner access" />
              </div>
            )
          ) : pending ? (
            <>
              <div className="owner-gate-heading">
                <h1>Save your operator token</h1>
                <p className="owner-subtitle">
                  Store this token in your password manager now. It is shown
                  once and cannot sign in until you confirm.
                </p>
              </div>
              <div className="owner-token-box">
                <output
                  className="owner-token-output"
                  aria-label="Generated operator token"
                >
                  {pending.operator_token}
                </output>
                <div className="owner-token-footer">
                  <CopyButton
                    value={pending.operator_token}
                    label="Copy operator token"
                  />
                </div>
              </div>
              <div className="owner-pending-actions">
                <button
                  type="button"
                  className="button-primary owner-submit"
                  disabled={busy}
                  onClick={handleConfirmSaved}
                >
                  {busy
                    ? "Confirming…"
                    : "I saved this in my password manager"}
                </button>
                <button
                  type="button"
                  className="owner-secondary-button"
                  disabled={busy}
                  onClick={() => {
                    setPending(undefined);
                    setSecret("");
                    setRecoveryCode("");
                  }}
                >
                  Discard
                </button>
              </div>
            </>
          ) : isUnclaimed && !isEnvironmentManaged ? (
            <>
              <div className="owner-gate-heading">
                <h1>Welcome to Vauxr</h1>
                <p className="owner-subtitle">
                  Run this command in your server console, then paste the
                  single-use code below to claim owner access.
                </p>
              </div>
              <CommandBlock command="vauxr owner claim" />
              <form className="owner-form" onSubmit={handleUnclaimedSubmit}>
                <label className="owner-field">
                  <span>Console claim code</span>
                  <input
                    type="password"
                    autoComplete="off"
                    placeholder="Paste claim code"
                    value={secret}
                    onChange={(e) => setSecret(e.target.value)}
                  />
                </label>
                <button
                  type="submit"
                  className="button-primary owner-submit"
                  disabled={busy || !secret.trim()}
                >
                  {busy ? "Claiming…" : "Claim server"}
                </button>
              </form>
            </>
          ) : isRecovery && !isEnvironmentManaged ? (
            <>
              <div className="owner-gate-heading">
                <h1>Recover owner access</h1>
                <p className="owner-subtitle">
                  Run this command in your server console for a single-use
                  recovery code. Paired devices and settings are preserved.
                </p>
              </div>
              <CommandBlock command="vauxr owner recover" />
              <form className="owner-form" onSubmit={handleUnclaimedSubmit}>
                <label className="owner-field">
                  <span>Recovery code</span>
                  <input
                    type="password"
                    autoComplete="off"
                    placeholder="Paste recovery code"
                    value={secret}
                    onChange={(e) => setSecret(e.target.value)}
                  />
                </label>
                <button
                  type="submit"
                  className="button-primary owner-submit"
                  disabled={busy || !secret.trim()}
                >
                  {busy ? "Recovering…" : "Recover access"}
                </button>
              </form>
            </>
          ) : (
            <>
              <div className="owner-gate-heading">
                <h1>Sign in to Vauxr</h1>
                <p className="owner-subtitle">
                  {isEnvironmentManaged
                    ? "Environment-managed owner access. Generate a new token with vauxr owner generate-token, update OPERATOR_TOKEN, and restart to rotate."
                    : "Enter your saved operator token to manage this server."}
                </p>
              </div>
              <form className="owner-form" onSubmit={handleLoginSubmit}>
                <label className="owner-field">
                  <span>Operator token</span>
                  <input
                    type="password"
                    autoComplete="current-password"
                    placeholder="vx_op_…"
                    value={secret}
                    onChange={(e) => setSecret(e.target.value)}
                  />
                </label>
                <button
                  type="submit"
                  className="button-primary owner-submit"
                  disabled={busy || !secret.trim()}
                >
                  {busy ? "Signing in…" : "Sign in"}
                </button>
              </form>

              {!isEnvironmentManaged && (
                <div className="owner-recovery-section">
                  <button
                    type="button"
                    className="owner-disclosure-toggle"
                    aria-expanded={showRecovery}
                    aria-controls="owner-recovery-panel"
                    onClick={() => setShowRecovery((open) => !open)}
                  >
                    <Icon
                      name="chevron-right"
                      size={14}
                      className={
                        showRecovery
                          ? "owner-chevron is-open"
                          : "owner-chevron"
                      }
                    />
                    <span>Lost access?</span>
                  </button>
                  {showRecovery && (
                    <div
                      id="owner-recovery-panel"
                      className="owner-recovery-panel"
                    >
                      <p className="owner-subtitle">
                        Generate a recovery code on your server. Paired devices
                        and settings are preserved.
                      </p>
                      <CommandBlock command="vauxr owner recover" />
                      <form
                        className="owner-form"
                        onSubmit={handleRecoverySubmit}
                      >
                        <label className="owner-field">
                          <span>Recovery code</span>
                          <input
                            type="password"
                            autoComplete="off"
                            placeholder="Paste recovery code"
                            value={recoveryCode}
                            onChange={(e) => setRecoveryCode(e.target.value)}
                          />
                        </label>
                        <button
                          type="submit"
                          className="owner-submit-secondary"
                          disabled={busy || !recoveryCode.trim()}
                        >
                          {busy ? "Recovering…" : "Recover access"}
                        </button>
                      </form>
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      </section>
    </div>
  );
}
