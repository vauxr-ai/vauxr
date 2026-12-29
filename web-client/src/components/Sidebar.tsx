import { useId, type RefObject } from "react";
import Appearance, { useAppearance } from "./Appearance";
import { useOwnerActions } from "../auth/OwnerGate";
import Icon, { type IconName } from "./Icon";
import type { ConnectionState } from "../hooks/useWebSocket";

const WORDMARK_GLYPHS = [
  "M0 0 H8 L14 21 L20 0 H28 L18 32 H10 Z",
  "M36 32 L46 0 H55 L65 32 H57 L55 25 H46 L44 32 Z M48 19 H53 L50.5 10 Z",
  "M72 0 H80 V22 C80 24.5 81.5 25.5 84.5 25.5 C87.5 25.5 89 24.5 89 22 V0 H97 V23 C97 29.5 92.5 32.5 84.5 32.5 C76.5 32.5 72 29.5 72 23 Z",
  "M104 0 H113 L118.5 11 L124 0 H133 L123.5 15.5 L133.5 32 H124.5 L118.5 20.5 L112.5 32 H103.5 L113.5 15.5 Z",
  "M140 0 H156 C163 0 166.5 3.5 166.5 9.5 C166.5 14 164.2 17.2 160 18.4 L167 32 H158 L152 19.5 H148 V32 H140 Z M148 6.5 V13.5 H155 C157.5 13.5 158.5 12.2 158.5 10 C158.5 7.8 157.5 6.5 155 6.5 Z",
] as const;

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
  const gradientId = useId();

  return (
    <aside aria-label="Primary navigation" className="app-sidebar">
      <div className="sidebar-brand">
        <h1 className="sidebar-brand-heading" aria-label="Vauxr">
          <svg
            viewBox="0 0 172 37"
            className="sidebar-wordmark"
            aria-hidden="true"
            focusable="false"
          >
            <defs>
              <linearGradient id={gradientId} x1="0" y1="0" x2="1" y2="1">
                <stop offset="0%" style={{ stopColor: "var(--brand-start)" }} />
                <stop offset="100%" style={{ stopColor: "var(--brand-end)" }} />
              </linearGradient>
            </defs>
            <g className="sidebar-wordmark-shadow" transform="translate(3, 3)">
              {WORDMARK_GLYPHS.map((d) => (
                <path key={`shadow-${d}`} d={d} />
              ))}
            </g>
            <g
              className="sidebar-wordmark-face"
              fill={`url(#${gradientId})`}
              fillRule="evenodd"
            >
              {WORDMARK_GLYPHS.map((d) => (
                <path key={`face-${d}`} d={d} />
              ))}
            </g>
          </svg>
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
