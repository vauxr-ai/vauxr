import { useEffect, useRef } from "react";
import type { LogEntry } from "../hooks/useWebSocket";

const DIR_STYLE: Record<LogEntry["dir"], string> = {
  tx: "text-emerald-400/90",
  rx: "text-cyan-300/90",
  sys: "text-zinc-500",
};

const DIR_LABEL: Record<LogEntry["dir"], string> = {
  tx: "TX",
  rx: "RX",
  sys: "SYS",
};

export function formatLogEntry(entry: LogEntry) {
  return `${new Date(entry.ts).toLocaleTimeString()} ${DIR_LABEL[entry.dir]} ${entry.text}`;
}

export default function EventLog({ entries }: { entries: LogEntry[] }) {
  const scroll = useRef<HTMLDivElement>(null);

  useEffect(() => {
    // Scroll the stream, never the workspace or the mobile companion around it.
    if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  }, [entries]);

  return (
    <section
      aria-label="Event log"
      className="relative flex h-full min-h-0 flex-1 flex-col border-t border-white/5"
    >
      <div ref={scroll} className="min-h-0 flex-1 overflow-y-auto px-3 py-1 font-mono text-[11px] leading-5"
        tabIndex={entries.length ? 0 : undefined}>
        {entries.length === 0 ? (
          <p className="text-zinc-600">No events recorded in this browser session.</p>
        ) : (
          entries.map((e, i) => (
            <div key={i} className="flex gap-3 whitespace-pre-wrap break-all">
              <span className="w-20 shrink-0 text-zinc-600">
                {new Date(e.ts).toLocaleTimeString()}
              </span>
              <span className={`w-8 shrink-0 font-semibold ${DIR_STYLE[e.dir]}`}>
                {DIR_LABEL[e.dir]}
              </span>
              <span className="text-zinc-300">{e.text}</span>
            </div>
          ))
        )}
      </div>
    </section>
  );
}
