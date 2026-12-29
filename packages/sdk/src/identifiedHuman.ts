/** Non-React speaker-ID event tracker for ``human.identified`` control messages. */

export interface IdentifiedHuman {
  id: string;
  name: string;
  confidence: number;
  sticky: boolean;
  avatar_url?: string;
  avatar_revision?: string;
}

export interface IdentifiedHumanControlMessage {
  type: string;
  human?: unknown;
  active_humans?: unknown;
}

export interface ParsedIdentifiedHuman {
  matched: boolean;
  human: IdentifiedHuman | null;
  activeHumans: IdentifiedHuman[] | null;
}

function isIdentifiedHuman(value: unknown): value is IdentifiedHuman {
  return (
    !!value &&
    typeof value === "object" &&
    typeof (value as { id?: unknown }).id === "string" &&
    typeof (value as { name?: unknown }).name === "string"
  );
}

export function parseIdentifiedHumanControl(
  message: IdentifiedHumanControlMessage,
): ParsedIdentifiedHuman {
  if (message.type !== "human.identified") {
    return { matched: false, human: null, activeHumans: null };
  }
  const human = isIdentifiedHuman(message.human) ? message.human : null;
  const activeHumans = Array.isArray(message.active_humans)
    ? message.active_humans.filter(isIdentifiedHuman)
    : null;
  return { matched: true, human, activeHumans };
}

export interface IdentifiedHumanState {
  human: IdentifiedHuman | null;
  activeHumans: IdentifiedHuman[];
}

export interface IdentifiedHumanTracker {
  readonly human: IdentifiedHuman | null;
  readonly activeHumans: IdentifiedHuman[];
  snapshot(): IdentifiedHumanState;
  handleControl(message: IdentifiedHumanControlMessage): boolean;
  clear(): void;
  subscribe(listener: (state: IdentifiedHumanState) => void): () => void;
}

/**
 * Stateful tracker for server ``human.identified`` events, tracking both the
 * primary identified ``human`` and ``activeHumans`` list.
 */
export function createIdentifiedHumanTracker(): IdentifiedHumanTracker {
  let human: IdentifiedHuman | null = null;
  let activeHumans: IdentifiedHuman[] = [];
  const listeners = new Set<(state: IdentifiedHumanState) => void>();

  const snapshot = (): IdentifiedHumanState => ({
    human,
    activeHumans: [...activeHumans],
  });

  const emit = () => {
    const state = snapshot();
    listeners.forEach((listener) => listener(state));
  };

  return {
    get human() {
      return human;
    },
    get activeHumans() {
      return activeHumans;
    },
    snapshot,
    handleControl(message: IdentifiedHumanControlMessage): boolean {
      const parsed = parseIdentifiedHumanControl(message);
      if (!parsed.matched) return false;
      human = parsed.human;
      if (parsed.activeHumans !== null) {
        activeHumans = parsed.activeHumans;
      } else if (parsed.human) {
        activeHumans = [parsed.human];
      } else {
        activeHumans = [];
      }
      emit();
      return true;
    },
    clear(): void {
      if (human === null && activeHumans.length === 0) return;
      human = null;
      activeHumans = [];
      emit();
    },
    subscribe(listener: (state: IdentifiedHumanState) => void): () => void {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
