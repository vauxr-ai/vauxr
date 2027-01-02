import { type RefObject } from "react";
import Appearance, { useAppearance } from "./Appearance";
import { useOwnerActions } from "../auth/OwnerGate";
import Icon, { type IconName } from "./Icon";
import type { ConnectionState } from "../hooks/useWebSocket";

const WORDMARK_GLYPHS = [
  "M0 0 H8 L14 21 L20 0 H28 L18 32 H10 Z",
  "M29 32 L39 0 H48 L58 32 H50 L48 25 H39 L37 32 Z M41 19 H46 L43.5 10 Z",
  "M63 0 H71 V22 C71 24.5 72.5 25.5 75.5 25.5 C78.5 25.5 80 24.5 80 22 V0 H88 V23 C88 29.5 83.5 32.5 75.5 32.5 C67.5 32.5 63 29.5 63 23 Z",
  "M95 0 H104 L109.5 11 L115 0 H124 L114.5 15.5 L124.5 32 H115.5 L109.5 20.5 L103.5 32 H94.5 L104.5 15.5 Z",
  "M131 0 H147 C154 0 157.5 3.5 157.5 9.5 C157.5 14 155.2 17.2 151 18.4 L158 32 H149 L143 19.5 H139 V32 H131 Z M139 6.5 V13.5 H146 C148.5 13.5 149.5 12.2 149.5 10 C149.5 7.8 148.5 6.5 146 6.5 Z",
] as const;

const WORDMARK_MASK_URI = `url("data:image/svg+xml,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 163 37"><g fill="#000" fill-rule="evenodd">${WORDMARK_GLYPHS.map((d) => `<path d="${d}"/>`).join("")}</g></svg>`,
)}")`;

export type SectionId = "agents" | "humans" | "devices" | "settings";

interface NavItem {
  id: SectionId;
  label: string;
  icon: IconName;
}

const NAV_ITEMS: NavItem[] = [
  { id: "agents", label: "Agents", icon: "agents" },
  { id: "humans", label: "Humans", icon: "users" },
  { id: "devices", label: "Devices", icon: "devices" },
  { id: "settings", label: "Settings", icon: "settings" },
];

interface Props {
  active: SectionId;
  onSelect: (id: SectionId) => void;
  connectionState: ConnectionState;
  deviceId: string;
  connectionError?: string;
  onOpenConnection?: () => void;
  connectionButtonRef?: RefObject<HTMLButtonElement>;
}

const CONNECTED_STATES: ConnectionState[] = [
  "connected",
  "listening",
  "processing",
  "speaking",
];

export default function Sidebar({
  active,
  onSelect,
  connectionState,
  deviceId,
  connectionError,
  onOpenConnection,
  connectionButtonRef,
}: Props) {
  const { theme, setTheme } = useAppearance();
  const { logout, busy, error } = useOwnerActions();
  const isConnected = CONNECTED_STATES.includes(connectionState);

  return (
    <aside aria-label="Primary navigation" className="app-sidebar">
      <div className="sidebar-brand">
        <h1 className="sidebar-brand-heading" aria-label="Vauxr">
          <span className="sidebar-wordmark-wrap" aria-hidden="true">
            <svg
              viewBox="0 0 163 37"
              className="sidebar-wordmark"
              aria-hidden="true"
              focusable="false"
            >
              <g className="sidebar-wordmark-shadow" transform="translate(3, 3)">
                {WORDMARK_GLYPHS.map((d) => (
                  <path key={`shadow-${d}`} d={d} />
                ))}
              </g>
            </svg>
            <span
              className="sidebar-wordmark-face"
              style={{
                maskImage: WORDMARK_MASK_URI,
                WebkitMaskImage: WORDMARK_MASK_URI,
              }}
            />
          </span>
        </h1>
        <p className="sidebar-brand-tagline">open-source voice gateway</p>
      </div>

      <nav aria-label="Sections" className="flex-1 space-y-1">
        {NAV_ITEMS.map((item) => {
          const isActive = active === item.id;
          return (
            <button
              key={item.id}
              type="button"
              aria-current={isActive ? "page" : undefined}
              onClick={() => onSelect(item.id)}
              className={`focus-ring group relative flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-sm transition-colors ${
                isActive
                  ? "bg-indigo-500/10 text-indigo-300"
                  : "text-zinc-400 hover:bg-white/5 hover:text-zinc-200"
              }`}
            >
              {isActive && (
                <span
                  aria-hidden
                  className="absolute inset-y-1 left-0 w-[2px] rounded-full bg-indigo-400 shadow-[0_0_10px_rgba(99,102,241,0.7)]"
                />
              )}
              <Icon
                name={item.icon}
                size={18}
                className={
                  isActive
                    ? "text-indigo-300"
                    : "text-zinc-500 group-hover:text-zinc-300"
                }
              />
              <span className="font-medium">{item.label}</span>
            </button>
          );
        })}
      </nav>

      <div className="sidebar-footer space-y-3">
        <Appearance theme={theme} onChange={setTheme} />
        <button className="logout" disabled={busy} onClick={logout}>
          Log out on this browser
        </button>
        {error && <p role="alert">{error}</p>}
        <button
          ref={connectionButtonRef}
          type="button"
          onClick={onOpenConnection}
          aria-haspopup="dialog"
          title={
            connectionError
              ? `Browser connection error: ${connectionError}`
              : "Browser voice connection settings"
          }
          className={`pill connection-status-pill focus-ring ${
            connectionError
              ? "connection-status-error"
              : isConnected
                ? "connection-status-connected"
                : "border-zinc-700/50 bg-zinc-800/40 text-zinc-400"
          }`}
        >
          <span
            aria-hidden
            className={`h-1.5 w-1.5 rounded-full ${
              connectionError
                ? ""
                : isConnected
                  ? "connection-status-dot"
                  : "bg-zinc-500"
            }`}
          />
          <span>{isConnected ? "Connected" : "Disconnected"}</span>
          {connectionError && (
            <span className="sr-only"> (connection error)</span>
          )}
        </button>
        {isConnected && deviceId && (
          <p
            className="px-1 text-[11px] text-zinc-500 truncate"
            title={deviceId}
          >
            {deviceId}
          </p>
        )}
      </div>
    </aside>
  );
}
