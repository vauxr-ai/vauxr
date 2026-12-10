import { useCallback, useEffect, useRef } from "react";
import type { createRealtime } from "@vauxr/sdk";

export function useMicCalibration(
  enabled: boolean,
  monitor: ReturnType<typeof createRealtime>["monitorMic"],
) {
  const lifetime = useRef<AbortController>();
  const stop = useCallback(() => lifetime.current?.abort(), []);
  useEffect(() => {
    if (!enabled || !navigator.permissions?.query) return;
    const effect = new AbortController();
    let permission: PermissionStatus | undefined;
    const sync = () => {
      if (effect.signal.aborted) return;
      if (permission?.state !== "granted") {
        stop();
      } else if (!lifetime.current || lifetime.current.signal.aborted) {
        const attempt = new AbortController();
        lifetime.current = attempt;
        void monitor(attempt.signal).catch(() => {});
      }
    };
    // Never request media just to prompt for calibration. Unknown or unsupported
    // permission states leave calibration to the next explicit Live capture.
    void navigator.permissions.query({ name: "microphone" }).then(status => {
      if (effect.signal.aborted) return;
      permission = status;
      status.addEventListener("change", sync);
      sync();
    }).catch(() => {});
    return () => {
      effect.abort();
      stop();
      permission?.removeEventListener("change", sync);
    };
  }, [enabled, monitor, stop]);
  return stop;
}
