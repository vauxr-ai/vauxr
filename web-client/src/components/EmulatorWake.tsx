import { useId, useState } from "react";
import { normalizeWakePhrase, wakePhraseLimit } from "../hooks/localWakeWord";

export interface EmulatorWakeProps {
  wakeStatus?: string;
  wakePack?: { downloading: boolean; installing: boolean; error: string; install: () => void };
  wakeSettings?: { phrase: string; available: boolean; save: (phrase: string) => void };
}

function WakePhrase({ phrase, available, save }: NonNullable<EmulatorWakeProps["wakeSettings"]>) {
  const inputId = useId();
  const [draft, setDraft] = useState(phrase);
  const [error, setError] = useState(false);
  return <details className="emulator-wake-settings" aria-hidden={!available || undefined}>
    <summary>Wake phrase</summary>
    <form onSubmit={event => {
      event.preventDefault();
      const next = normalizeWakePhrase(draft);
      setError(!next);
      if (next) { setDraft(next); save(next); }
    }}>
      <label htmlFor={inputId}>English wake phrase</label>
      <div>
        <input id={inputId} className="focus-ring" value={draft} maxLength={wakePhraseLimit} autoComplete="off"
          aria-invalid={error || undefined} aria-describedby={error ? inputId + "-error" : undefined}
          onChange={event => { setDraft(event.target.value); setError(false); }} />
        <button type="submit" disabled={draft === phrase}>Save</button>
      </div>
      {error && <p id={inputId + "-error"} role="alert">Use English words separated by spaces.</p>}
    </form>
  </details>;
}

export default function EmulatorWake({ wakeStatus, wakePack, wakeSettings }: EmulatorWakeProps) {
  // Keep the status row in the layout; the separate callout owns pack messages.
  const status = wakePack ? undefined : wakeStatus;
  return <div className="emulator-wake">
    <p className="voice-status-line" role="status" title={status}>{status}</p>
    {wakeSettings && <WakePhrase {...wakeSettings} />}
    {wakePack ? <div className="emulator-wake-callout rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-200">
      <p>Chrome’s on-device English speech pack enables wake words. Action still works.</p>
      <button type="button" className="focus-ring rounded-lg border border-amber-500/30 bg-amber-500/10 hover:bg-amber-500/20"
        onClick={wakePack.install} disabled={wakePack.installing}>
        {wakePack.installing ? "Installing English speech pack…" : "Install English speech pack"}
      </button>
      {(wakePack.downloading || wakePack.error) && <p role="status">
        {wakePack.error || (wakePack.installing ? "Download in progress." : "Chrome is downloading the pack.")}
      </p>}
    </div> : null}
  </div>;
}
