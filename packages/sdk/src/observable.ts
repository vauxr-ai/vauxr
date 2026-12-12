export function ref<T>(): { current: T | undefined };
export function ref<T>(current: T): { current: T };
export function ref<T>(current?: T) { return { current }; }

// Publish only actual changes so UI subscribers can render lazily.
export function observable() {
  const listeners = new Set<() => void>();
  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    stateCell<T>(initial: T) {
      let value = initial;
      return [() => value, (next: T | ((prev: T) => T)) => {
        const updated = typeof next === "function" ? (next as (prev: T) => T)(value) : next;
        if (Object.is(value, updated)) return;
        value = updated;
        for (const listener of listeners) listener();
      }] as const;
    },
  };
}
