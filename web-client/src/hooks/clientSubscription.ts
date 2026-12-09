import { useEffect, useReducer } from "react";

export function useClientSubscription<T extends { subscribe(listener: () => void): () => void }>(client: T) {
  const [, update] = useReducer(value => value + 1, 0);
  useEffect(() => client.subscribe(update), [client]);
  return client;
}
