import { useState } from "react";
import { createSocket, type SocketOptions } from "@vauxr/sdk";
import { useClientSubscription } from "./clientSubscription";
export type { ConnectionState, LogEntry } from "@vauxr/sdk";

export function useWebSocket(options: SocketOptions, shared?: ReturnType<typeof createSocket>) {
  const [socket] = useState(() => shared ?? createSocket(options));
  const current = useClientSubscription(socket);
  return { ...current };
}
