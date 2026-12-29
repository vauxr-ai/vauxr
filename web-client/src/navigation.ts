import type { SectionId } from "./components/Sidebar";

export const SETTINGS_SCREEN_IDS = [
  "stt",
  "tts",
  "realtime",
  "models",
  "plugins",
  "apps",
  "webhooks",
  "security",
  "privacy",
] as const;

export type SettingsScreenId = (typeof SETTINGS_SCREEN_IDS)[number];

export const DEFAULT_SECTION: SectionId = "agents";
export const DEFAULT_SETTINGS_SCREEN: SettingsScreenId = "stt";

export interface NavRoute {
  section: SectionId;
  settingsScreen: SettingsScreenId;
}

const VALID_SECTIONS = new Set<string>(["agents", "humans", "devices", "settings"]);
const VALID_SETTINGS_SCREENS = new Set<string>(SETTINGS_SCREEN_IDS);

export function isSectionId(value: string): value is SectionId {
  return VALID_SECTIONS.has(value);
}

export function isSettingsScreenId(value: string): value is SettingsScreenId {
  return VALID_SETTINGS_SCREENS.has(value);
}

/**
 * Parse `window.location.hash` into a validated navigation route.
 * Accepts `#/agents`, `#/humans`, `#/devices`, `#/settings`, `#/settings/<screen>`,
 * as well as legacy/shorthand forms without a leading slash (e.g. `#devices`, `#settings/plugins`).
 * Falls back safely to the default section and default Settings screen on empty or unknown hashes.
 */
export function parseNavHash(hash: string): NavRoute {
  const cleaned = hash.replace(/^#\/?/, "").replace(/\/+$/, "").trim();
  if (!cleaned) {
    return { section: DEFAULT_SECTION, settingsScreen: DEFAULT_SETTINGS_SCREEN };
  }
  const [rawSection, rawSub] = cleaned.split("/", 2);
  const section = rawSection.toLowerCase();
  if (!isSectionId(section)) {
    return { section: DEFAULT_SECTION, settingsScreen: DEFAULT_SETTINGS_SCREEN };
  }
  if (section === "settings") {
    const sub = rawSub ? rawSub.toLowerCase() : "";
    return {
      section: "settings",
      settingsScreen: isSettingsScreenId(sub) ? sub : DEFAULT_SETTINGS_SCREEN,
    };
  }
  return { section, settingsScreen: DEFAULT_SETTINGS_SCREEN };
}

/**
 * Format a navigation route as a canonical URL hash (`#/agents`, `#/settings/plugins`, etc.).
 */
export function formatNavHash(route: NavRoute): string {
  if (route.section === "settings") {
    return `#/settings/${route.settingsScreen}`;
  }
  return `#/${route.section}`;
}

/**
 * Build a relative URL string that preserves the current pathname and query string
 * while updating only the hash fragment.
 */
export function buildNavUrl(
  route: NavRoute,
  loc: Pick<Location, "pathname" | "search"> = window.location,
): string {
  return `${loc.pathname}${loc.search}${formatNavHash(route)}`;
}
