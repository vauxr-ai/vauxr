import { useEffect, useRef, useState } from "react";
import { useHumans, type ApiHuman } from "../hooks/useHumans";
import Icon from "./Icon";
import Modal from "./Modal";
import RefreshButton from "./RefreshButton";
import HumanAvatar from "./HumanAvatar";
import EnrollVoiceModal from "./EnrollVoiceModal";

function dismissActionMenu(button: HTMLButtonElement): HTMLElement {
  const menu = button.closest<HTMLDetailsElement>("details.agent-actions");
  if (!menu) return button;
  const actions = menu.querySelector<HTMLElement>(".agent-actions-list");
  if (actions) actions.inert = true;
  menu.open = false;
  return menu.querySelector<HTMLElement>("summary") || button;
}

function positionActionTooltip(
  trigger: HTMLElement,
  pointer?: { x: number; y: number },
) {
  const tooltip = trigger.querySelector<HTMLElement>('[role="tooltip"]');
  if (!tooltip) return;
  const box = tooltip.getBoundingClientRect();
  const target = trigger.getBoundingClientRect();
  const margin = 8;
  const offset = 12;
  let x = pointer ? pointer.x + offset : target.right - box.width;
  if (pointer && x + box.width > window.innerWidth - margin) {
    x = pointer.x - box.width - offset;
  }
  let y = pointer ? pointer.y - box.height / 2 : target.bottom + offset;
  if (!pointer && y + box.height > window.innerHeight - margin) {
    y = target.top - box.height - offset;
  }
  tooltip.style.setProperty(
    "--tooltip-x",
    `${Math.max(margin, Math.min(x, window.innerWidth - box.width - margin))}px`,
  );
  tooltip.style.setProperty(
    "--tooltip-y",
    `${Math.max(margin, Math.min(y, window.innerHeight - box.height - margin))}px`,
  );
}

export default function HumansPanel({
  refreshVersion = 0,
}: {
  refreshVersion?: number;
}) {
  const api = useHumans();
  const [humans, setHumans] = useState<ApiHuman[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");

  const [selectedId, setSelectedId] = useState("");
  const [editingName, setEditingName] = useState(false);
  const [nameDraft, setNameDraft] = useState("");

  const avatarReturnFocus = useRef<HTMLButtonElement>(null);
  const [avatarOpen, setAvatarOpen] = useState(false);
  const [avatarBusy, setAvatarBusy] = useState(false);
  const [avatarError, setAvatarError] = useState("");

  const enrollReturnFocus = useRef<HTMLElement>(null);
  const [enrollId, setEnrollId] = useState("");

  const deleteReturnFocus = useRef<HTMLElement>(null);
  const [deleteId, setDeleteId] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  const selected = humans.find((h) => h.id === selectedId);
  const enrollingHuman = humans.find((h) => h.id === enrollId);
  const deletingHuman = humans.find((h) => h.id === deleteId);

  const refresh = async () => {
    try {
      setHumans(await api.listHumans());
      setError("");
    } catch {
      setError("Unable to load humans. Try refreshing.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refresh();
  }, [refreshVersion]);

  useEffect(() => {
    const closeMenus = (event: PointerEvent | KeyboardEvent) => {
      if (document.querySelector("dialog[open]")) return;
      const escape = event instanceof KeyboardEvent && event.key === "Escape";
      if (event instanceof KeyboardEvent && !escape) return;
      document
        .querySelectorAll<HTMLDetailsElement>(".agent-actions[open]")
        .forEach((menu) => {
          if (escape || !menu.contains(event.target as Node)) {
            const actions = menu.querySelector<HTMLElement>(".agent-actions-list");
            if (actions) actions.inert = true;
            menu.open = false;
            if (escape) menu.querySelector<HTMLElement>("summary")?.focus();
          }
        });
    };
    document.addEventListener("pointerdown", closeMenus);
    document.addEventListener("keydown", closeMenus);
    return () => {
      document.removeEventListener("pointerdown", closeMenus);
      document.removeEventListener("keydown", closeMenus);
    };
  }, []);

  async function uploadAvatar(file?: File) {
    if (!file || !selected || avatarBusy) return;
    if (
      !["image/png", "image/jpeg", "image/webp"].includes(file.type) ||
      file.size > 2 * 1024 * 1024
    ) {
      setAvatarError("Choose a PNG, JPEG or WebP image up to 2 MB.");
      return;
    }
    setAvatarBusy(true);
    setAvatarError("");
    try {
      const meta = await api.uploadHumanAvatar(selected.id, file);
      setHumans((current) =>
        current.map((h) => (h.id === selected.id ? { ...h, ...meta } : h)),
      );
      setAvatarOpen(false);
      setSaved("Avatar saved.");
    } catch {
      setAvatarError("Avatar upload failed. Try another image or retry.");
    } finally {
      setAvatarBusy(false);
    }
  }

  async function removeAvatar() {
    if (!selected || avatarBusy) return;
    setAvatarBusy(true);
    setAvatarError("");
    try {
      await api.deleteHumanAvatar(selected.id);
      setHumans((current) =>
        current.map((h) =>
          h.id === selected.id
            ? { ...h, avatar_url: undefined, avatar_revision: undefined }
            : h,
        ),
      );
      setAvatarOpen(false);
      setSaved("Avatar removed.");
    } catch {
      setAvatarError("Unable to remove avatar. Try again.");
    } finally {
      setAvatarBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <section className="card agent-inventory" aria-label="Recognized humans">
        <div className="section-heading">
          <div>
            <h2>Recognized humans</h2>
            <p>
              Enroll voiceprints so Vauxr can identify who is speaking across devices.
            </p>
          </div>
          <RefreshButton
            label="Refresh humans"
            busy={loading || busy}
            onClick={refresh}
          />
        </div>
        {error && (
          <p role="alert" className="p-5 text-red-300">
            {error}
          </p>
        )}
        {loading ? (
          <p role="status" className="p-5">
            Loading humans…
          </p>
        ) : humans.length === 0 ? (
          <div className="empty-state">
            <Icon name="users" size={32} />
            <h3>No humans yet</h3>
            <p>
              Add a human profile and enroll a voiceprint to enable voice identification.
            </p>
          </div>
        ) : (
          <ul className="agent-list">
            {humans.map((human) => (
              <li key={human.id} data-human-id={human.id}>
                <button
                  type="button"
                  className="agent-avatar-edit"
                  aria-label={`Edit avatar for ${human.name}`}
                  title="Edit avatar"
                  onClick={(event) => {
                    (avatarReturnFocus as { current: HTMLButtonElement | null }).current =
                      event.currentTarget;
                    setSelectedId(human.id);
                    setAvatarError("");
                    setAvatarOpen(true);
                  }}
                >
                  <HumanAvatar
                    url={human.avatar_url}
                    revision={human.avatar_revision}
                  />
                  <span className="avatar-edit-badge" aria-hidden="true">
                    ✎
                  </span>
                </button>
                <div className="agent-name">
                  <div className="agent-inline-title">
                    {editingName && selectedId === human.id ? (
                      <form
                        id="rename-human"
                        onSubmit={async (event) => {
                          event.preventDefault();
                          if (!selected) return;
                          setBusy(true);
                          setError("");
                          setSaved("");
                          try {
                            const renamed = await api.renameHuman(
                              selected.id,
                              nameDraft.trim(),
                            );
                            setHumans((current) =>
                              current.map((h) =>
                                h.id === renamed.id ? renamed : h,
                              ),
                            );
                            setNameDraft(renamed.name);
                            setEditingName(false);
                            setSaved("Name saved.");
                          } catch (failure) {
                            setError(
                              failure instanceof Error
                                ? failure.message
                                : "Unable to save the name.",
                            );
                          } finally {
                            setBusy(false);
                          }
                        }}
                      >
                        <label className="sr-only" htmlFor="human-name-edit">
                          Human name
                        </label>
                        <input
                          id="human-name-edit"
                          value={nameDraft}
                          maxLength={200}
                          required
                          disabled={busy}
                          autoFocus
                          onChange={(event) => setNameDraft(event.target.value)}
                          onKeyDown={(event) => {
                            if (event.key === "Escape" && !busy) {
                              setNameDraft(selected?.name || "");
                              setEditingName(false);
                              setError("");
                            }
                          }}
                        />
                        <div className="name-edit-actions">
                          <button
                            type="submit"
                            aria-label="Save name"
                            title="Save name"
                            className="name-edit-save"
                            disabled={busy || !nameDraft.trim()}
                          >
                            <svg
                              width="18"
                              height="18"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              aria-hidden="true"
                            >
                              <path d="m5 12 4 4L19 6" />
                            </svg>
                          </button>
                          <button
                            type="button"
                            aria-label="Cancel name edit"
                            title="Cancel name edit"
                            className="name-edit-cancel"
                            disabled={busy}
                            onClick={() => {
                              setNameDraft(selected?.name || "");
                              setEditingName(false);
                              setError("");
                            }}
                          >
                            <svg
                              width="18"
                              height="18"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2"
                              strokeLinecap="round"
                              aria-hidden="true"
                            >
                              <path d="m6 6 12 12M18 6 6 18" />
                            </svg>
                          </button>
                        </div>
                      </form>
                    ) : (
                      <h3 aria-label={human.name} title={human.name}>
                        {human.name}
                        <button
                          type="button"
                          aria-label={`Edit name for ${human.name}`}
                          title="Edit name"
                          onClick={() => {
                            setSelectedId(human.id);
                            setNameDraft(human.name);
                            setEditingName(true);
                            setSaved("");
                            setError("");
                          }}
                        >
                          <svg
                            width="16"
                            height="16"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.6"
                            aria-hidden="true"
                          >
                            <path d="m15 5 4 4M4 20l4-1L20 7a2.8 2.8 0 0 0-4-4L5 15Z" />
                          </svg>
                        </button>
                      </h3>
                    )}
                  </div>
                  <p>
                    {human.has_voiceprint
                      ? `Voiceprint · ${human.sample_count} ${human.sample_count === 1 ? "sample" : "samples"}`
                      : "No voiceprint enrolled"}
                  </p>
                </div>

                {human.has_voiceprint && (
                  <span className="pill human-voiceprint-pill">Voice enrolled</span>
                )}

                <details
                  className="agent-actions"
                  onToggle={(event) => {
                    const actions = event.currentTarget.querySelector<HTMLElement>(
                      ".agent-actions-list",
                    );
                    if (actions) {
                      actions.inert = !event.currentTarget.open;
                      if (event.currentTarget.open) {
                        const trigger = event.currentTarget
                          .querySelector("summary")!
                          .getBoundingClientRect();
                        event.currentTarget.dataset.placement =
                          trigger.bottom +
                            6 +
                            actions.getBoundingClientRect().height >
                          window.innerHeight - 16
                            ? "above"
                            : "below";
                      }
                    }
                  }}
                >
                  <summary
                    aria-label={`Actions for ${human.name}`}
                    onClick={(event) => {
                      const menu = event.currentTarget
                        .parentElement as HTMLDetailsElement;
                      const actions =
                        menu.querySelector<HTMLElement>(".agent-actions-list");
                      if (actions) actions.inert = menu.open;
                    }}
                  >
                    ⋯
                  </summary>
                  <div className="agent-actions-list">
                    <button
                      type="button"
                      className="agent-route-action"
                      aria-label={`Enroll voice for ${human.name}`}
                      onClick={(event) => {
                        (enrollReturnFocus as { current: HTMLElement | null }).current = dismissActionMenu(
                          event.currentTarget,
                        );
                        setEnrollId(human.id);
                      }}
                    >
                      <Icon name="waveform" size={20} />
                      {human.has_voiceprint ? "Re-enroll voice" : "Enroll voice"}
                    </button>

                    <span
                      className="agent-action-tooltip-trigger"
                      tabIndex={!human.has_voiceprint ? 0 : undefined}
                      aria-label={
                        !human.has_voiceprint
                          ? `Clear voiceprint for ${human.name} unavailable`
                          : undefined
                      }
                      aria-describedby={
                        !human.has_voiceprint
                          ? `clear-vp-reason-${human.id}`
                          : undefined
                      }
                      onPointerEnter={(event) => {
                        if (event.pointerType !== "touch") {
                          positionActionTooltip(event.currentTarget, {
                            x: event.clientX,
                            y: event.clientY,
                          });
                        }
                      }}
                      onPointerMove={(event) => {
                        if (event.pointerType !== "touch") {
                          positionActionTooltip(event.currentTarget, {
                            x: event.clientX,
                            y: event.clientY,
                          });
                        }
                      }}
                      onFocus={(event) => {
                        if (event.currentTarget.matches(":focus-visible")) {
                          positionActionTooltip(event.currentTarget);
                        }
                      }}
                    >
                      <button
                        type="button"
                        className="agent-route-action"
                        disabled={!human.has_voiceprint || busy}
                        onClick={async (event) => {
                          dismissActionMenu(event.currentTarget);
                          setBusy(true);
                          setError("");
                          try {
                            const updated = await api.clearVoiceprint(human.id);
                            setHumans((current) =>
                              current.map((h) =>
                                h.id === updated.id ? updated : h,
                              ),
                            );
                            setSaved("Voiceprint cleared.");
                          } catch {
                            setError("Unable to clear voiceprint.");
                          } finally {
                            setBusy(false);
                          }
                        }}
                      >
                        <Icon name="mic-off" size={20} />
                        Clear voiceprint
                      </button>
                      {!human.has_voiceprint && (
                        <span
                          role="tooltip"
                          className="agent-action-tooltip"
                          id={`clear-vp-reason-${human.id}`}
                        >
                          No voiceprint enrolled yet
                        </span>
                      )}
                    </span>

                    <button
                      type="button"
                      className="agent-delete-action"
                      disabled={busy}
                      onClick={(event) => {
                        (deleteReturnFocus as { current: HTMLElement | null }).current = dismissActionMenu(
                          event.currentTarget,
                        );
                        setDeleteId(human.id);
                        setDeleteError("");
                      }}
                    >
                      <Icon name="trash" size={20} />
                      Delete human
                    </button>
                  </div>
                </details>
              </li>
            ))}
          </ul>
        )}
      </section>

      {saved && <p role="status">{saved}</p>}

      {enrollingHuman && (
        <EnrollVoiceModal
          human={enrollingHuman}
          returnFocus={enrollReturnFocus}
          onClose={() => setEnrollId("")}
          onSave={async (samples) => {
            const updated = await api.enrollVoiceprint(
              enrollingHuman.id,
              samples,
              true,
            );
            setHumans((current) =>
              current.map((h) => (h.id === updated.id ? updated : h)),
            );
            setSaved(`Voiceprint saved for ${updated.name}.`);
          }}
          onClear={async () => {
            const updated = await api.clearVoiceprint(enrollingHuman.id);
            setHumans((current) =>
              current.map((h) => (h.id === updated.id ? updated : h)),
            );
            setSaved(`Voiceprint cleared for ${updated.name}.`);
          }}
        />
      )}

      {deletingHuman && (
        <Modal
          title="Delete human"
          returnFocus={deleteReturnFocus}
          onClose={() => {
            if (!deleting) setDeleteId("");
          }}
        >
          <p>
            Delete <strong>{deletingHuman.name}</strong>? Their profile, avatar, and
            voiceprint will be permanently removed.
          </p>
          {deleteError && <p role="alert">{deleteError}</p>}
          {deleting && <p role="status">Deleting…</p>}
          <div className="modal-actions">
            <button
              type="button"
              disabled={deleting}
              onClick={() => setDeleteId("")}
            >
              Cancel
            </button>
            <button
              type="button"
              className="button-primary"
              disabled={deleting}
              onClick={async () => {
                setDeleting(true);
                setDeleteError("");
                try {
                  await api.deleteHuman(deletingHuman.id);
                  await refresh();
                  setDeleteId("");
                  setSelectedId("");
                  setSaved("Human deleted.");
                  document
                    .querySelector<HTMLButtonElement>(".agent-create-action > button")
                    ?.focus();
                } catch (err) {
                  setDeleteError(
                    err instanceof Error
                      ? err.message
                      : "Unable to delete human. Refresh and retry.",
                  );
                } finally {
                  setDeleting(false);
                }
              }}
            >
              {deleting ? "Deleting…" : "Delete human"}
            </button>
          </div>
        </Modal>
      )}

      {avatarOpen && selected && (
        <Modal
          title="Edit avatar"
          className="avatar-editor-modal"
          returnFocus={avatarReturnFocus}
          onClose={() => {
            if (!avatarBusy) setAvatarOpen(false);
          }}
        >
          <p>Choose a PNG, JPEG or WebP image up to 2 MB.</p>
          <label
            className="avatar-dropzone"
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              if (!avatarBusy) void uploadAvatar(event.dataTransfer.files[0]);
            }}
          >
            <HumanAvatar
              url={selected.avatar_url}
              revision={selected.avatar_revision}
            />
            <strong>
              {avatarBusy ? "Uploading…" : "Drop an image here or choose a file"}
            </strong>
            <input
              type="file"
              aria-label="Choose avatar"
              accept="image/png,image/jpeg,image/webp"
              disabled={avatarBusy}
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = "";
                if (file) void uploadAvatar(file);
              }}
            />
          </label>
          {avatarError && <p role="alert">{avatarError}</p>}
          <div className="modal-actions">
            {selected.avatar_url && (
              <button
                type="button"
                disabled={avatarBusy}
                onClick={() => void removeAvatar()}
              >
                Remove avatar
              </button>
            )}
            <button
              type="button"
              disabled={avatarBusy}
              onClick={() => setAvatarOpen(false)}
            >
              Cancel
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
