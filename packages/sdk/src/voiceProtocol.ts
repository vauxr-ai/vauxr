/** Shared WebSocket voice turn protocol constants and follow-up window helpers. */

// Shared by client cancellation paths; authenticated WS contract tested by pytest.
export const ABORT_MESSAGE = { type: "abort" } as const;

/** Default hands-free WebSocket follow-up listening window before expiring. */
export const DEFAULT_FOLLOW_UP_WINDOW_MS = 12_000;

export interface FollowUpWindow {
  /** Whether a follow-up window timer is currently armed. */
  readonly active: boolean;
  /** Arm (or re-arm) the follow-up expiry timer. */
  arm(onExpire: () => void, windowMs?: number): void;
  /** Cancel any pending follow-up expiry timer. */
  cancel(): void;
}

/**
 * Manage the bounded hands-free follow-up listening window after ``audio.end``.
 * Follow-up is an opportunity, not permission to retain the microphone forever.
 */
export function createFollowUpWindow(
  defaultWindowMs = DEFAULT_FOLLOW_UP_WINDOW_MS,
): FollowUpWindow {
  let timer: ReturnType<typeof setTimeout> | undefined;
  return {
    get active(): boolean {
      return timer !== undefined;
    },
    arm(onExpire: () => void, windowMs = defaultWindowMs): void {
      if (timer !== undefined) clearTimeout(timer);
      timer = setTimeout(() => {
        timer = undefined;
        onExpire();
      }, windowMs);
    },
    cancel(): void {
      if (timer !== undefined) {
        clearTimeout(timer);
        timer = undefined;
      }
    },
  };
}
