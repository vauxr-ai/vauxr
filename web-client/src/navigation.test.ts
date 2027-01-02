import { describe, expect, it } from "vitest";
import {
  buildNavUrl,
  DEFAULT_SECTION,
  DEFAULT_SETTINGS_SCREEN,
  formatNavHash,
  parseNavHash,
  SETTINGS_SCREEN_IDS,
} from "./navigation";

describe("navigation hash parsing and formatting", () => {
  it("falls back to default section and settings screen on empty or unknown hashes", () => {
    for (const raw of ["", "#", "#/", "#/unknown", "#/settings/unknown", "#foo/bar/baz", "#/   "]) {
      const parsed = parseNavHash(raw);
      if (raw === "#/settings/unknown") {
        expect(parsed).toEqual({ section: "settings", settingsScreen: DEFAULT_SETTINGS_SCREEN });
      } else {
        expect(parsed).toEqual({ section: DEFAULT_SECTION, settingsScreen: DEFAULT_SETTINGS_SCREEN });
      }
    }
  });

  it("parses all top-level sections with or without leading slash", () => {
    expect(parseNavHash("#/agents")).toEqual({ section: "agents", settingsScreen: "stt" });
    expect(parseNavHash("#/humans")).toEqual({ section: "humans", settingsScreen: "stt" });
    expect(parseNavHash("#/devices")).toEqual({ section: "devices", settingsScreen: "stt" });
    expect(parseNavHash("#devices")).toEqual({ section: "devices", settingsScreen: "stt" });
    expect(parseNavHash("#/DEVICES/")).toEqual({ section: "devices", settingsScreen: "stt" });
  });

  it("parses #/settings and every Settings subsection", () => {
    expect(parseNavHash("#/settings")).toEqual({ section: "settings", settingsScreen: "stt" });
    for (const screen of SETTINGS_SCREEN_IDS) {
      expect(parseNavHash(`#/settings/${screen}`)).toEqual({
        section: "settings",
        settingsScreen: screen,
      });
      expect(parseNavHash(`#settings/${screen}`)).toEqual({
        section: "settings",
        settingsScreen: screen,
      });
    }
  });

  it("formats canonical hashes and preserves pathname and query parameters", () => {
    expect(formatNavHash({ section: "agents", settingsScreen: "plugins" })).toBe("#/agents");
    expect(formatNavHash({ section: "devices", settingsScreen: "stt" })).toBe("#/devices");
    expect(formatNavHash({ section: "humans", settingsScreen: "stt" })).toBe("#/humans");
    expect(formatNavHash({ section: "settings", settingsScreen: "plugins" })).toBe("#/settings/plugins");
    expect(formatNavHash({ section: "settings", settingsScreen: "models" })).toBe("#/settings/models");

    expect(
      buildNavUrl(
        { section: "settings", settingsScreen: "plugins" },
        { pathname: "/console/", search: "?claim=abc&foo=1" },
      ),
    ).toBe("/console/?claim=abc&foo=1#/settings/plugins");
  });
});
