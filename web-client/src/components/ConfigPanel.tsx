import EmulatorSwitch from "./EmulatorSwitch";
import Modal from "./Modal";
import { useEffect, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";
import { ApiError } from "../auth/api";
import { browserIdentity, maintainIdentity } from "../auth/browser";

export function validateVoiceUrl(value: string) {
  const url = new URL(value);
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  if (
    url.protocol !== scheme ||
    url.host !== location.host ||
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    url.pathname !== "/device"
  )
    throw new Error(
      "Use the current server authority (hostname and port), matching WS/WSS transport and /device path. No credentials or query strings.",
    );
  return url.href;
}
interface Props {
  powerSlot: HTMLDivElement | null;
  modalOpen?: boolean;
  onCloseModal?: () => void;
  returnFocus?: RefObject<HTMLElement>;
  chatOnly?: boolean;
  connected: boolean;
  connecting?: boolean;
  onEnrollmentChange?: (pending: boolean) => void;
  onErrorChange?: (error: string) => void;
  onConnect: (url: string, deviceId: string, token: string) => void;
  onDisconnect: () => void;
  onPowerOn?: () => void;
  onPowerChange?: (on: boolean) => void;
}
export default function ConfigPanel({
  powerSlot,
  modalOpen = false,
  onCloseModal,
  returnFocus,
  chatOnly = false,
  connected,
  connecting = false,
  onEnrollmentChange,
  onErrorChange,
  onConnect,
  onDisconnect,
  onPowerOn,
  onPowerChange,
}: Props) {
  const [url, setUrl] = useState(
    `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/device`
  );
  const [message, setMessage] = useState("");
  const [active, setActive] = useState(false);
  const [enrolling, setEnrolling] = useState(false);
  const release = useRef<() => void>();
  const stopRequested = useRef(false);
  const disconnect = useRef(onDisconnect);
  disconnect.current = onDisconnect;
  const fallbackReturnFocus = useRef<HTMLElement>(null);
  const errorCallback = useRef(onErrorChange);
  errorCallback.current = onErrorChange;
  useEffect(() => {
    errorCallback.current?.(message);
  }, [message]);
  useEffect(() => {
    const stop = () => {
      stopRequested.current = true;
      disconnect.current();
      release.current?.();
    };
    const channel = new BroadcastChannel("vauxr-voice");
    channel.onmessage = stop;
    window.addEventListener("voice-stop", stop);
    window.addEventListener("pagehide", stop);
    return () => {
      stop();
      channel.close();
      window.removeEventListener("voice-stop", stop);
      window.removeEventListener("pagehide", stop);
    };
  }, []);
  async function connect(recover: boolean) {
    if (active || enrolling) return;
    onPowerOn?.();
    setEnrolling(true);
    setMessage("");
    onEnrollmentChange?.(true);
    try {
      const endpoint = validateVoiceUrl(url);
      if (!isSecureContext || !navigator.locks || !crypto.subtle)
        throw new Error(
          "Browser voice requires HTTPS or localhost and Web Locks/WebCrypto support. HTTP administration remains available.",
        );
      stopRequested.current = false;
      await navigator.locks.request(
        "vauxr-browser-voice",
        { ifAvailable: true },
        async (lock) => {
          if (!lock)
            throw new Error(
              "Voice is active in another tab. Disconnect it first.",
            );
          setActive(true);
          onPowerChange?.(true);
          let timer: number | undefined;
          try {
            const identity = await browserIdentity(recover);
            if (stopRequested.current) return;
            onConnect(endpoint, identity.deviceId, identity.token!);
            onEnrollmentChange?.(false);
            setEnrolling(false);
            let polling = false;
            timer = window.setInterval(
              async () => {
                if (polling || stopRequested.current) return;
                polling = true;
                try {
                  const old = identity.token;
                  await maintainIdentity(identity);
                  if (old !== identity.token && !stopRequested.current) {
                    disconnect.current();
                    onConnect(endpoint, identity.deviceId, identity.token!);
                  }
                } catch (err) {
                  const detail =
                    err instanceof ApiError
                      ? `status=${err.status}${err.code ? ` code=${err.code}` : ""}${err.path ? ` path=${err.path}` : ""}`
                      : err instanceof Error
                        ? err.message
                        : "unknown error";
                  console.warn(
                    `[vauxr] Periodic browser identity check failed; disconnecting (${detail})`,
                  );
                  setMessage(
                    "Browser access could not be verified. Disconnected. Retry after one minute; revoked or lost credentials require explicit re-enrollment.",
                  );
                  disconnect.current();
                  release.current?.();
                } finally {
                  polling = false;
                }
              },
              60000 + Math.random() * 5000,
            );
            await new Promise<void>((resolve) => {
              release.current = resolve;
            });
            // Let a running durable-save/ACK finish before releasing logout's lock.
            while (polling)
              await new Promise((resolve) => setTimeout(resolve, 25));
          } finally {
            window.clearInterval(timer);
            release.current = undefined;
            setActive(false);
            onPowerChange?.(false);
          }
        },
      );
    } catch (e) {
      const detail =
        e instanceof ApiError
          ? `status=${e.status}${e.code ? ` code=${e.code}` : ""}${e.path ? ` path=${e.path}` : ""}`
          : e instanceof Error
            ? e.message
            : "Browser enrollment failed.";
      console.error(
        `[vauxr] Browser voice connection/enrollment failed (recover=${recover}): ${detail}`,
      );
      setMessage(e instanceof Error ? e.message : "Browser enrollment failed.");
    } finally {
      setEnrolling(false);
      onEnrollmentChange?.(false);
    }
  }
  return (
    <>
      {powerSlot && createPortal(
        <EmulatorSwitch label="Power" checked={active} pending={active && connecting}
          disabled={!active && enrolling}
          onToggle={() => {
            if (!active) {
              void connect(false);
              return;
            }
            stopRequested.current = true;
            setActive(false);
            onPowerChange?.(false);
            onEnrollmentChange?.(false);
            onDisconnect();
            release.current?.();
          }} />, powerSlot)}
      {modalOpen && onCloseModal && (
        <Modal
          title={chatOnly ? "Browser connection (text-only)" : "Browser voice connection"}
          onClose={onCloseModal}
          returnFocus={returnFocus ?? fallbackReturnFocus}
          className="browser-connection-modal"
        >
          <div className="browser-connection-dialog-body space-y-4">
            {message && <p role="alert">{message}</p>}
            <p>
              Powering on enrolls this browser for text and any agent-enabled voice modes. Its key and
              credential stay in this browser profile; one tab owns this browser connection at a time.
              Power is off after reload. Logout revokes browser access and clears its
              credential. Retired identities re-enroll automatically; use the button below to
              re-enroll manually with the saved key.
            </p>
            <label className="block space-y-1.5">
              <span>Voice WebSocket URL</span>
              <input className="block w-full" value={url} disabled={active}
                onChange={event => setUrl(event.target.value)} />
            </label>
            <p className="text-xs text-zinc-400">
              {connected
                ? "Connected"
                : active
                  ? "Connecting or disconnected transport; disconnect before retrying."
                  : "Disconnected"}
            </p>
            <div className="browser-connection-actions">
              <button
                type="button"
                disabled={active}
                onClick={() => {
                  if (
                    window.confirm(
                      "Retire this browser identity’s current access and re-enroll with its saved key?",
                    )
                  ) {
                    void connect(true);
                  }
                }}
              >
                Re-enroll this browser
              </button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
