import { useEffect, useRef, useState } from "react";
import CloseButton from "./CloseButton";
import type { ConnectionState, LogEntry } from "../hooks/useWebSocket";
import EventLog, { formatLogEntry } from "./EventLog";
import StatusBar from "./StatusBar";
import MicMonitor from "./MicMonitor";
import type { MicHistory } from "../hooks/micHistory";

const bounds = () => {
  const max = Math.floor(window.innerHeight * .6);
  return { min: Math.min(160, max), max };
};
const clamp = (value: number, { min, max }: ReturnType<typeof bounds>) => Math.max(min, Math.min(max, value));

interface Props {
  entries: LogEntry[];
  state: ConnectionState;
  transcript: string;
  micHistory: MicHistory;
  onClear: () => void;
  onClose: () => void;
}

export default function LogPane({ entries, state, transcript, micHistory, onClear, onClose }: Props) {
  const [tab, setTab] = useState<"log" | "monitor">("log");
  const [range, setRange] = useState(bounds);
  const [requested, setRequested] = useState(240);
  const [copyMessage, setCopyMessage] = useState("");
  const height = clamp(requested, range);
  const close = useRef<HTMLButtonElement>(null);
  const drag = useRef<{ pointer: number; y: number; height: number }>();

  useEffect(() => {
    close.current?.focus();
    const update = () => setRange(bounds());
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(entries.map(formatLogEntry).join("\n"));
      setCopyMessage("Log copied.");
    } catch {
      setCopyMessage("Could not copy the log. You can select and copy its text.");
    }
  };

  return <section id="browser-session-log" aria-labelledby="browser-session-log-title" className="log-pane"
    style={{ blockSize: height }} onKeyDown={event => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      onClose();
    }}>
    <div role="separator" aria-label="Resize Log" aria-orientation="horizontal" aria-controls="browser-session-log"
      aria-valuemin={range.min} aria-valuemax={range.max} aria-valuenow={height} aria-valuetext={`${height} pixels tall`}
      tabIndex={0} className="log-resize focus-ring"
      onKeyDown={event => {
        const next = { ArrowUp: height + 16, ArrowDown: height - 16, Home: range.min, End: range.max }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        setRequested(clamp(next, range));
      }}
      onPointerDown={event => {
        if (event.button !== 0 || drag.current) return;
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current = { pointer: event.pointerId, y: event.clientY, height };
      }}
      onPointerMove={event => {
        const start = drag.current;
        if (start?.pointer === event.pointerId)
          setRequested(clamp(start.height + start.y - event.clientY, range));
      }}
      onLostPointerCapture={event => {
        if (drag.current?.pointer === event.pointerId) drag.current = undefined;
      }} />
    <header className="log-pane-header">
      <h2 id="browser-session-log-title" className="sr-only">Log</h2>
      <div role="tablist" aria-label="Session diagnostics" onKeyDown={event => {
        const next = event.key === "Home" ? "log" : event.key === "End" ? "monitor"
          : ["ArrowLeft", "ArrowRight"].includes(event.key) ? (tab === "log" ? "monitor" : "log") : undefined;
        if (!next) return;
        event.preventDefault();
        setTab(next);
        event.currentTarget.querySelector<HTMLButtonElement>(`#session-tab-${next}`)?.focus();
      }}>
        {(["log", "monitor"] as const).map(id =>
          <button key={id} type="button" role="tab" className="focus-ring" id={`session-tab-${id}`}
            aria-controls={`session-panel-${id}`} aria-selected={tab === id} tabIndex={tab === id ? 0 : -1}
            onClick={() => setTab(id)}>{id === "log" ? "Log" : "Monitor"}</button>)}
      </div>
      <div className="log-pane-actions" style={{ visibility: tab === "log" ? undefined : "hidden" }}>
        <button type="button" className="focus-ring" disabled={!entries.length} onClick={() => void copy()}>Copy</button>
        <button type="button" className="focus-ring" disabled={!entries.length}
          onClick={() => { setCopyMessage(""); onClear(); }}>Clear</button>
      </div>
      <CloseButton ref={close} label="Close Log" onClick={onClose} />
    </header>
    <div className="log-pane-content" id="session-panel-log" role="tabpanel" aria-labelledby="session-tab-log" hidden={tab !== "log"}>
      <div className="log-pane-status"><StatusBar state={state} transcript={transcript} /></div>
      {copyMessage && <p role="status" className="log-copy-status">{copyMessage}</p>}
      <EventLog entries={entries} />
    </div>
    <div className="log-pane-content" id="session-panel-monitor" role="tabpanel" aria-labelledby="session-tab-monitor"
      hidden={tab !== "monitor"} tabIndex={0}>
      {tab === "monitor" && <MicMonitor history={micHistory} />}
    </div>
  </section>;
}
