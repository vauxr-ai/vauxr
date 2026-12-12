import { useId, useState } from "react";
import "./AnnouncementMessage.css";

const STORAGE_KEY = "vauxr-test-announcement";
export const DEFAULT_ANNOUNCEMENT = "Hello world! this is the vauxr speaker test announcement. I sure hope you can hear me";

export function readAnnouncementMessage() {
  try {
    return localStorage.getItem(STORAGE_KEY) || DEFAULT_ANNOUNCEMENT;
  } catch {
    return DEFAULT_ANNOUNCEMENT;
  }
}

export default function AnnouncementMessage({
  focusInput = false,
  onSave,
  onDirtyChange,
}: {
  focusInput?: boolean;
  onSave?: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const helpId = useId();
  const [draft, setDraft] = useState(readAnnouncementMessage);
  const [status, setStatus] = useState<"saved" | "error">();

  return (
    <form className="announcement-message-form" onSubmit={event => {
      event.preventDefault();
      const message = draft.trim() || DEFAULT_ANNOUNCEMENT;
      try {
        localStorage.setItem(STORAGE_KEY, message);
      } catch {
        setStatus("error");
        return;
      }
      setDraft(message);
      setStatus("saved");
      onDirtyChange?.(false);
      onSave?.();
    }}>
      <label className="device-field">
        Announcement message
        <input autoFocus={focusInput} value={draft} aria-describedby={helpId} onChange={event => {
          setDraft(event.target.value);
          setStatus(undefined);
          onDirtyChange?.(event.target.value !== readAnnouncementMessage());
        }} />
      </label>
      <p id={helpId} className="device-muted">Used by Test on every device in this browser. Save a blank message to restore the default.</p>
      <button className="button-primary" type="submit">Save message</button>
      {status === "saved" && <p role="status">Message saved</p>}
      {status === "error" && <p role="alert">Could not save the message in this browser.</p>}
    </form>
  );
}
