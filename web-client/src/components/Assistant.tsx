import AgentAvatar from "./AgentAvatar";
import HumanAvatar from "./HumanAvatar";
import type { IdentifiedSpeaker } from "../hooks/useUsers";
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import CloseButton from "./CloseButton";

interface Props {
  open: boolean;
  onOpen: (open: boolean) => void;
  route: string;
  closeRef?: RefObject<HTMLButtonElement>;
  avatar?: {url?: string; revision?: string};
  speaker?: IdentifiedSpeaker | null;
  state: string;
  connection: ReactNode | ((powerSlot: HTMLDivElement | null) => ReactNode);
  children: ReactNode;
  log?: ReactNode;
}
const MOBILE_QUERY = "(max-width: 760px)";
const FOCUSABLE =
  'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), summary, [tabindex="0"]';

export default function Assistant({
  open,
  onOpen,
  route,
  closeRef,
  avatar,
  speaker,
  state,
  connection,
  children,
  log,
}: Props) {
  const [mobile, setMobile] = useState(false);
  const [powerSlot, setPowerSlot] = useState<HTMLDivElement | null>(null);
  const panel = useRef<HTMLElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const defaultClose = useRef<HTMLButtonElement>(null);
  const close = closeRef ?? defaultClose;

  useEffect(() => {
    const media = window.matchMedia?.(MOBILE_QUERY);
    const update = () => setMobile(!!media?.matches);
    update();
    media?.addEventListener("change", update);
    return () => media?.removeEventListener("change", update);
  }, []);

  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement as HTMLElement | null;
    close.current?.focus();
    const keyboard = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onOpen(false);
      }
      if (event.key !== "Tab" || !window.matchMedia?.(MOBILE_QUERY).matches)
        return;
      const nodes = [
        ...(panel.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []),
      ].filter((element) => {
        if (!element.getClientRects().length) return false;
        // Closed details may retain descendant rectangles but cannot receive focus.
        for (
          let parent = element.parentElement;
          parent && parent !== panel.current;
          parent = parent.parentElement
        ) {
          if (
            parent instanceof HTMLDetailsElement &&
            !parent.open &&
            parent.querySelector(":scope > summary") !== element
          )
            return false;
        }
        return true;
      });
      const first = nodes[0];
      const last = nodes[nodes.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    };
    window.addEventListener("keydown", keyboard);
    return () => {
      window.removeEventListener("keydown", keyboard);
      // The opener is remounted when the close button is replaced.
      (trigger.current ?? (previous?.isConnected ? previous : null))?.focus();
    };
  }, [open, onOpen, close]);

  useEffect(() => {
    const media = window.matchMedia?.(MOBILE_QUERY);
    const background =
      panel.current
        ?.closest(".app-shell")
        ?.querySelectorAll<HTMLElement>(".management, .app-sidebar") ?? [];
    const previous = new Map(
      [...background].map((element) => [element, element.inert]),
    );
    const apply = () => {
      for (const element of background) {
        element.inert = previous.get(element)! || (open && !!media?.matches);
      }
    };
    apply();
    media?.addEventListener("change", apply);
    return () => {
      media?.removeEventListener("change", apply);
      for (const element of background) element.inert = previous.get(element)!;
    };
  }, [open]);

  useEffect(() => {
    const element = panel.current;
    const shell = element?.closest<HTMLElement>(".app-shell");
    if (!element || !shell) return;
    const property = "--voice-dock-reserve";
    const previous = shell.style.getPropertyValue(property);
    const measure = () => {
      // Reserve the dock's real height and bottom offset, including wrapped states.
      const reserve = open
        ? 0
        : Math.max(0, window.innerHeight - element.getBoundingClientRect().top);
      shell.style.setProperty(property, `${Math.ceil(reserve)}px`);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
      if (previous) shell.style.setProperty(property, previous);
      else shell.style.removeProperty(property);
    };
  }, [open]);

  return (
    <section
      id="voice-companion"
      ref={panel}
      className={`companion ${open ? "is-open" : "is-collapsed"}${log ? " with-log" : ""}`}
      aria-label="Voice Assistant"
      role={open && mobile ? "dialog" : "region"}
      aria-modal={open && mobile ? true : undefined}
    >
      <header className="companion-header">
        {open && (
          <div className="companion-heading">
            <span className="eyebrow">Voice Assistant</span>
            <div className="companion-route">{avatar && <AgentAvatar {...avatar}/>}<h2>{route}</h2></div>
            <div className="companion-speaker-slot" aria-live="polite">
              {speaker ? (
                <span className="companion-speaker-badge" title={speaker.name}>
                  <HumanAvatar url={speaker.avatar_url} revision={speaker.avatar_revision} size={14} className="companion-speaker-avatar" />
                  <span className="companion-speaker-name">{speaker.name}</span>
                </span>
              ) : (
                <span className="companion-speaker-placeholder" aria-hidden="true" />
              )}
            </div>
            <p role="status" className="voice-status-line" title={state}>{state}</p>
          </div>
        )}
        <div className="companion-header-actions">
          <div ref={setPowerSlot} />
          {open && <CloseButton ref={close} label="Collapse Voice Assistant" onClick={() => onOpen(false)} />}
        </div>
      </header>
      {/* Both owners stay mounted when collapsed or navigating. */}
      <div className="companion-body">
        {children}
        <div className="companion-connection">{typeof connection === "function" ? connection(powerSlot) : connection}</div>
      </div>
      {!open && (
        <button type="button" className="companion-expand focus-ring" ref={trigger}
          onClick={() => onOpen(true)} aria-expanded={false} aria-controls="voice-companion"
          aria-label="Expand Voice Assistant">
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none"
            stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"
            strokeLinejoin="round" aria-hidden="true">
            <path d="M3 7V3h4m2 0h4v4m0 2v4H9m-2 0H3V9" />
          </svg>
        </button>
      )}
      {log}
    </section>
  );
}
