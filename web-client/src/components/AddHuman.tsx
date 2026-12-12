import { useRef, useState } from "react";
import Modal from "./Modal";
import { useHumans, type ApiHuman } from "../hooks/useHumans";

export default function AddHuman({
  onCreated,
}: {
  onCreated: (human: ApiHuman) => Promise<void> | void;
}) {
  const api = useHumans();
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError("");
    try {
      const created = await api.createHuman(trimmed);
      setName("");
      setOpen(false);
      await onCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to add human. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="agent-create-action">
      <button
        ref={trigger}
        type="button"
        className="button-primary"
        aria-haspopup="dialog"
        onClick={() => {
          setError("");
          setOpen(true);
        }}
      >
        + Add Human
      </button>
      {open && (
        <Modal
          title="Add Human"
          className="human-create-modal"
          onClose={() => {
            if (!busy) setOpen(false);
          }}
          returnFocus={trigger}
        >
          <p>
            Create a profile so Vauxr can recognize who is speaking across your voice devices.
          </p>
          <form onSubmit={submit} className="space-y-4">
            <div className="space-y-1.5">
              <label htmlFor="new-human-name" className="block text-sm font-medium">
                Name
              </label>
              <input
                id="new-human-name"
                type="text"
                className="w-full"
                maxLength={200}
                required
                autoFocus
                disabled={busy}
                placeholder="e.g. Alex"
                value={name}
                onChange={(event) => setName(event.target.value)}
              />
            </div>
            {error && <p role="alert">{error}</p>}
            <div className="modal-actions">
              <button type="button" disabled={busy} onClick={() => setOpen(false)}>
                Cancel
              </button>
              <button
                type="submit"
                className="button-primary"
                disabled={busy || !name.trim()}
              >
                {busy ? "Adding…" : "Add Human"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}
