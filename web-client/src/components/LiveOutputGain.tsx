import { useId, useState } from "react";

export type OutputGain = {
  override_db: number | null;
  effective_db: number;
  server_default_db: number;
  min_db: number;
  max_db: number;
};

export default function LiveOutputGain({ gain, onSave }: {
  gain: OutputGain;
  onSave: (db: number | null) => void;
}) {
  const id = useId();
  const [draft, setDraft] = useState(String(gain.override_db ?? gain.effective_db));
  const db = Number(draft);
  const valid = draft.trim() !== "" && Number.isFinite(db) && db >= gain.min_db && db <= gain.max_db;
  return <div className="device-field speech-field">
    <label htmlFor={id}>Live output gain (dB)</label>
    <input id={id} type="number" min={gain.min_db} max={gain.max_db} step="any"
      aria-describedby={`${id}-help`} value={draft} onChange={event => setDraft(event.target.value)} />
    <p id={`${id}-help`} className="device-muted">
      {gain.override_db === null ? "Inheriting server default" : "Device override"}: {gain.effective_db} dB.
      {" "}Range: {gain.min_db} to {gain.max_db} dB. 0 dB leaves audio unchanged. Applies to new Live sessions.
    </p>
    <button type="button" disabled={!valid || db === gain.override_db} onClick={() => onSave(db)}>Save gain override</button>
    <button type="button" disabled={gain.override_db === null}
      onClick={() => onSave(null)}>
      Inherit server gain ({gain.server_default_db} dB)
    </button>
  </div>;
}
