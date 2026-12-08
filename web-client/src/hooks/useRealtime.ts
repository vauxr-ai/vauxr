import { useEffect, useState } from "react";
import { createRealtime } from "@vauxr/client";
import { useClientSubscription } from "./clientSubscription";

export function useRealtime(send: (message: Record<string, unknown>) => void, shared?: ReturnType<typeof createRealtime>) {
  const [transport] = useState(() => shared ?? createRealtime(send));
  useEffect(() => transport.stop, [transport]);
  const current = useClientSubscription(transport);
  return { ...current };
}
