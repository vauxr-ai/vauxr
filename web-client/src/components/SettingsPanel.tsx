import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ComponentProps } from "react";
import TelemetrySettings from "./TelemetrySettings";
import PluginsPanel from "./PluginsPanel";
import AccessPanel from "./AccessPanel";
import AppsIntegrationsPanel from "./AppsIntegrationsPanel";
import WebhooksPanel from "./WebhooksPanel";
import { ModelProviders, VoiceProviders } from "./ProviderSettings";
import Icon, { type IconName } from "./Icon";
import { DEFAULT_SETTINGS_SCREEN, type SettingsScreenId } from "../navigation";
const screens: {
  id: SettingsScreenId;
  label: string;
  description: string;
  icon: IconName;
}[] = [
  {
    id: "stt",
    label: "Speech to text",
    description: "STT services & models",
    icon: "mic",
  },
  {
    id: "tts",
    label: "Text to speech",
    description: "TTS models & voices",
    icon: "volume",
  },
  {
    id: "realtime",
    label: "Realtime",
    description: "Live voice connections",
    icon: "connection",
  },
  {
    id: "models",
    label: "Model providers",
    description: "Connections & shared credentials",
    icon: "agents",
  },
  {
    id: "plugins",
    label: "Plugins",
    description: "Registered settings & packages",
    icon: "api",
  },
  {
    id: "apps",
    label: "Apps & Integrations",
    description: "Connect external agents",
    icon: "connection",
  },
  {
    id: "webhooks",
    label: "Webhooks",
    description: "Device gesture actions",
    icon: "api",
  },
  {
    id: "security",
    label: "Access & security",
    description: "Identity lifecycle & recovery",
    icon: "rotate-key",
  },
  {
    id: "privacy",
    label: "Privacy & telemetry",
    description: "Usage data & controls",
    icon: "api",
  },
];
export default function SettingsPanel(
  props: ComponentProps<typeof WebhooksPanel> & {
    activeScreen?: SettingsScreenId;
    onSelectScreen?: (screen: SettingsScreenId) => void;
    requestedScreen?: { id: string; nonce: number } | null;
  },
) {
  const { activeScreen, onSelectScreen, requestedScreen, ...webhooksProps } = props;
  const [uncontrolledScreen, setUncontrolledScreen] = useState<SettingsScreenId>(
    activeScreen ?? DEFAULT_SETTINGS_SCREEN,
  );
  const screen: SettingsScreenId = activeScreen ?? uncontrolledScreen;
  const selectScreen = (next: SettingsScreenId) => {
    if (onSelectScreen) {
      onSelectScreen(next);
    } else {
      setUncontrolledScreen(next);
    }
  };
  useEffect(() => {
    if (requestedScreen) {
      const matched = screens.find((s) => s.id === requestedScreen.id);
      if (matched) {
        setDirty(false);
        selectScreen(matched.id);
      }
    }
  }, [requestedScreen]);
  const [dirty, setDirty] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const previousScreen = useRef(screen);
  useLayoutEffect(() => {
    if (previousScreen.current !== screen) {
      previousScreen.current = screen;
      setDirty(false);
      heading.current?.focus();
      if (screen === "privacy") content.current?.scrollIntoView({ block: "start" });
    }
  }, [screen]);
  useEffect(() => {
    props.onDirtyChange?.(dirty);
    return () => props.onDirtyChange?.(false);
  }, [dirty, props.onDirtyChange]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  const current = screens.find((s) => s.id === screen) ?? screens[0];
  const navigateScreen = (nextScreen: string) => {
    if (nextScreen === screen) return;
    const target = screens.find((s) => s.id === nextScreen);
    if (!target) return;
    if (dirty && !confirm("Discard unsaved Settings edits?")) return;
    setDirty(false);
    selectScreen(target.id);
  };
  return (
    <div className="settings-layout administration">
      <nav className="settings-nav" aria-label="Settings sections">
        {screens.map((s) => (
          <button
            key={s.id}
            aria-current={screen === s.id ? "page" : undefined}
            onClick={() => navigateScreen(s.id)}
          >
            <Icon name={s.icon} />
            <span>
              <strong>{s.label}</strong>
              <small>{s.description}</small>
            </span>
            <Icon name="chevron-right" size={14} />
          </button>
        ))}
      </nav>
      <div className="settings-content" ref={content}>
        <h2 ref={heading} tabIndex={-1} className="sr-only">
          {current.label} settings
        </h2>
        {(["stt", "tts", "realtime"] as const).map(
          (kind) =>
            screen === kind && (
              <VoiceProviders key={kind} kind={kind} onDirtyChange={setDirty} />
            ),
        )}
        {screen === "privacy" && <TelemetrySettings />}
        {screen === "models" && <ModelProviders onDirtyChange={setDirty} />}
        {screen === "plugins" && (
          <PluginsPanel
            onDirtyChange={setDirty}
            onNavigate={navigateScreen}
          />
        )}
        {screen === "apps" && (
          <AppsIntegrationsPanel onNavigate={navigateScreen} />
        )}
        {screen === "security" && (
          <AccessPanel mode="security" onNavigate={navigateScreen} />
        )}
        {screen === "webhooks" && (
          <WebhooksPanel {...webhooksProps} onDirtyChange={setDirty} />
        )}
      </div>
    </div>
  );
}
