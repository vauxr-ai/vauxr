---
name: Vauxr management
version: alpha
description: Quiet violet management UI, with semantic dark and light themes.
colors:
  edit-ink-dark: "rgb(96, 165, 250)"
  edit-ink-light: "rgb(37, 99, 235)"
  status-ok: "rgb(16, 185, 129)"
  status-ok-dot: "rgb(52, 211, 153)"
  status-ok-ink-dark: "rgb(110, 231, 183)"
  status-ok-ink-light: "rgb(18, 101, 77)"
  status-error: "rgb(220, 84, 95)"
  voice-start: "rgb(228, 210, 255)"
  voice-mid: "rgb(177, 139, 234)"
  voice-end: "rgb(157, 119, 220)"
  action-start: "rgb(135, 80, 208)"
  action-mid: "rgb(133, 68, 225)"
  action-end: "rgb(98, 38, 184)"
  action-hover-start: "rgb(146, 86, 223)"
  action-hover-mid: "rgb(139, 78, 219)"
  action-hover-end: "rgb(118, 52, 208)"
  canvas-dark: "#111214"
  panel-dark: "#1b1c20"
  panel-raised-dark: "#24252b"
  line-dark: "#34353e"
  text-dark: "#f0eff5"
  muted-dark: "#a6a5b2"
  accent-dark: "#bda0ff"
  accent-ink-dark: "#21113e"
  neutral-50-dark: "rgb(250, 250, 252)"
  neutral-100-dark: "rgb(241, 240, 245)"
  neutral-200-dark: "rgb(222, 221, 230)"
  neutral-300-dark: "rgb(198, 197, 209)"
  neutral-400-dark: "rgb(171, 170, 185)"
  neutral-500-dark: "rgb(153, 152, 168)"
  neutral-600-dark: "rgb(119, 118, 135)"
  neutral-700-dark: "rgb(66, 66, 78)"
  neutral-800-dark: "rgb(43, 44, 51)"
  neutral-900-dark: "rgb(29, 30, 35)"
  neutral-950-dark: "rgb(19, 20, 24)"
  accent-100-dark: "rgb(237, 226, 255)"
  accent-200-dark: "rgb(219, 199, 255)"
  accent-300-dark: "rgb(199, 171, 255)"
  accent-400-dark: "rgb(183, 146, 251)"
  accent-500-dark: "rgb(139, 92, 226)"
  accent-600-dark: "rgb(115, 70, 200)"
  accent-700-dark: "rgb(95, 53, 172)"
  accent-800-dark: "rgb(72, 41, 129)"
  accent-900-dark: "rgb(49, 31, 83)"
  accent-950-dark: "rgb(30, 20, 48)"
  canvas-light: "#f5f4f8"
  panel-light: "#fff"
  panel-raised-light: "#efedf5"
  line-light: "#d9d6e3"
  text-light: "#24212d"
  muted-light: "#656071"
  accent-light: "#6c3bc2"
  accent-ink-light: "#fff"
  neutral-50-light: "rgb(20, 18, 27)"
  neutral-100-light: "rgb(36, 33, 45)"
  neutral-200-light: "rgb(48, 44, 59)"
  neutral-300-light: "rgb(65, 60, 78)"
  neutral-400-light: "rgb(88, 82, 104)"
  neutral-500-light: "rgb(103, 97, 118)"
  neutral-600-light: "rgb(121, 115, 136)"
  neutral-700-light: "rgb(195, 190, 207)"
  neutral-800-light: "rgb(232, 229, 239)"
  neutral-900-light: "rgb(246, 244, 250)"
  neutral-950-light: "rgb(255, 255, 255)"
  accent-100-light: "rgb(58, 26, 111)"
  accent-200-light: "rgb(74, 34, 137)"
  accent-300-light: "rgb(95, 44, 171)"
  accent-400-light: "rgb(112, 65, 190)"
  brand-start-dark: "#a78bfa"
  brand-end-dark: "#c084fc"
  brand-shadow-dark: "#22d3ee"
  brand-tagline-dark: "#22d3ee"
  brand-start-light: "#7c3aed"
  brand-end-light: "#a855f7"
  brand-shadow-light: "#c4b5fd"
  brand-tagline-light: "#0e7490"
  primary: "#bda0ff"
typography:
  body:
    fontFamily: Inter, ui-sans-serif, system-ui, sans-serif
    fontSize: 16px
    lineHeight: "1.55"
  heading:
    fontFamily: Inter, ui-sans-serif, system-ui, sans-serif
    fontSize: 36px
    letterSpacing: -0.045em
  label:
    fontFamily: Inter, ui-sans-serif, system-ui, sans-serif
    fontSize: 13px
    fontWeight: 550
  menu:
    fontFamily: Inter, ui-sans-serif, system-ui, sans-serif
    fontSize: 14px
    fontWeight: 550
  mono:
    fontFamily: ui-monospace, SFMono-Regular, Menlo, monospace
    fontSize: 13px
rounded:
  control: 10px
  surface: 18px
  modal: 22px
  menu-row: 11px
  tooltip: 12px
spacing:
  tight: 8px
  compact: 12px
  control: 16px
  panel: 24px
components:
  device-led-channel:
    backgroundColor: "{colors.line-dark}"
  button-primary:
    textColor: "#ffffff"
    rounded: "{rounded.control}"
    typography: "{typography.label}"
  button-primary-hover:
    textColor: "#ffffff"
    rounded: "{rounded.control}"
  button-primary-active:
    textColor: "#ffffff"
    rounded: "{rounded.control}"
  modal:
    backgroundColor: "{colors.panel-dark}"
    textColor: "{colors.text-dark}"
    rounded: "{rounded.modal}"
  modal-light:
    backgroundColor: "{colors.panel-light}"
    textColor: "{colors.text-light}"
    rounded: "{rounded.modal}"
  overflow-menu:
    backgroundColor: "{colors.panel-dark}"
    textColor: "{colors.text-dark}"
    width: "252px"
    rounded: "{rounded.surface}"
  overflow-menu-item:
    height: "48px"
    rounded: "{rounded.menu-row}"
    typography: "{typography.menu}"
  overflow-menu-item-hover:
    rounded: "{rounded.menu-row}"
  overflow-menu-item-active:
    rounded: "{rounded.menu-row}"
  popover:
    backgroundColor: "{colors.panel-dark}"
    textColor: "{colors.text-dark}"
  popover-light:
    backgroundColor: "{colors.panel-light}"
    textColor: "{colors.text-light}"
  switch:
    typography: "{typography.label}"
  pipeline-graph:
    typography: "{typography.label}"
  disabled-reason-tooltip:
    rounded: "{rounded.tooltip}"
---

## Overview

Ada owns this current design contract. Update it in the **same PR** as UI changes.
The external Vauxr web-client design spec is the decision log; this document
records the current rules, not superseded feedback. Existing React/CSS primitives
are the implementation: do not introduce a component framework to restyle them.

Before each UI deployment, review the actual diff and desktop/phone, light/dark
screenshots against these rules and the current spec with fresh eyes. An isolated,
read-only reviewer is appropriate. Fix actionable inconsistencies before cutover;
report a one-line design-review result and any acceptance limits. A documentation-only
update does not need an image rebuild or deployment.

Format: [google-labs-code/design.md](https://github.com/google-labs-code/design.md).

## Colors

Source: [index.css](web-client/src/index.css) and
[Tailwind configuration](web-client/tailwind.config.js). Use semantic variables
for new surfaces and controls; avoid adding near-duplicate colors.

| Token | Dark | Light | Purpose |
| --- | --- | --- | --- |
| `--canvas` | `#111214` | `#f5f4f8` | Application background |
| `--panel` | `#1b1c20` | `#ffffff` | Cards, dialogs, menu panels |
| `--panel-raised` | `#24252b` | `#efedf5` | Raised areas, hover surfaces, tooltips |
| `--line` | `#34353e` | `#d9d6e3` | Quiet boundaries |
| `--text` | `#f0eff5` | `#24212d` | Primary text |
| `--muted` | `#a6a5b2` | `#656071` | Secondary text |
| `--accent` | `#bda0ff` | `#6c3bc2` | Violet emphasis and focus |
| `--accent-ink` | `#21113e` | `#ffffff` | Text on semantic accent fills |
| `--brand-start` | `#a78bfa` | `#7c3aed` | Sidebar wordmark gradient start |
| `--brand-end` | `#c084fc` | `#a855f7` | Sidebar wordmark gradient end |
| `--brand-shadow` | `#22d3ee` | `#c4b5fd` | Sidebar wordmark chiseled offset stroke |
| `--brand-tagline` | `#22d3ee` | `#0e7490` | Sidebar wordmark monospace tagline (AA contrast) |

CSS also defines RGB ramps `--neutral-50` through `--neutral-950` and
`--accent-100` through `--accent-950`. Tailwind's legacy `zinc` and `indigo`
names map to those ramps; `indigo` is the violet system, not a second palette.
`bg`, `surface`, and `surface-2` map to canvas, panel, and raised panel.
Consult the declarations for theme-specific ramp values rather than duplicating them.

Primary gradients currently use explicit shared-class stops (below). The older
`--primary-gradient` declaration is not the final `.button-primary` background.
Legacy fixed-color utilities remain; this contract does not claim a completed
all-token migration or an automated contrast audit. Maintain readable text and
visible state/focus in both themes; never use color as the only state cue.

## Typography

Use the YAML typography scale and the existing Tailwind font families. The heading token is the desktop maximum: page headings remain responsive at `clamp(28px, 3vw, 36px)`. Body line height is 1.55. Mobile inputs use 16px type to prevent zoom. Monospace is reserved for IDs and diagnostics.

## Layout

Prefer the existing 4/8px rhythm: 8px tight gaps, 12–16px control spacing, 20–24px panel padding. These spacing values describe conventions, not new CSS variables. One shell heading per page; no duplicate workspace title. Icon hit targets are normally 44px even when artwork is smaller.

## Elevation & Depth

`--surface-shadow: 0 4px 24px #00000012` is quiet card elevation. Overlays can use deeper shadows and thin `--line` borders. Avoid heavy nested boxes. The legacy Tailwind glow utilities are not new default elevations.

## Shapes

Use `--radius-control: 10px` and `--radius-surface: 18px`; preserve intentional component distinctions: dialogs 22px, menu rows 11px, tooltips 12px. Existing `.card` uses 14px; do not claim every surface has already migrated.

## Components

### Primary and secondary actions

Use the shared `.button-primary` class for primary actions, including **+ Add Agent**
at the top right above the list. White text, violet gradient, subtle top highlight:

| State | Current shared treatment |
| --- | --- |
| Rest | `linear-gradient(125deg, #8750d0 0%, #8544e1 42%, #6226b8 100%)` |
| Hover | `linear-gradient(110deg, #9256df 0%, #8b4edb 42%, #7634d0 100%)`, brighter highlight/glow |
| Press | Opacity `.9`, inset shadow and quieter outer shadow |
| Focus | Visible 2px accent outline with 4px offset |

Background position and shadow may transition; **no lift, translation, or scale**
on hover or press. Disabled actions retain recognizable styling without hover
feedback. Secondary controls are quieter, using panel/line/raised tokens. Neutral actions echo the Voice Assistant: accent border on hover and inset shadow on press, with no layout movement.
Refresh actions are small icon-only controls with accessible names/tooltips,
adequate touch targets, and retained loading/error feedback.

Speaker controls keep the neutral **Test** and edit actions beside the Output
volume slider. The editor opens an anchored, non-modal popover without moving the
card. Focus the message on open, dismiss with Escape or the shared close control,
and restore focus to the edit action on save or explicit dismissal. Settings →
Text to speech contains the Announcement message field for the same saved
browser preference.

### Dialogs and loading

Use [Modal](web-client/src/components/Modal.tsx): center horizontally **and**
vertically, standard × close, Escape dismissal, contained keyboard focus, inert
background, and focus return to the visible launching control.

Modal footer actions use `.modal-actions`: one right-aligned row, secondary action
before primary, with intrinsic-width buttons (including Delete agent). Do not apply
footer styling to navigation, refresh controls or inline editing. Add Agent exposes
“How to create a custom agent” as a keyboard-accessible external guide link with an
explicit new-tab hint; opening it must preserve the in-progress form. Until the
guide in documentation PR #121 merges, link to its published documentation branch.

Data-loading dialogs reserve their final viewport-constrained footprint immediately.
Show a centered [LoadingIndicator](web-client/src/components/LoadingIndicator.tsx)
spinner with an accessible loading name, not visible “Loading …” placeholder prose.
Do not expand from a short loading box after data arrives.

At 1366×768 desktop and 390×844 phone, in both themes, dialogs must fit without
inner scrollbars **or hidden/clipped content**. The no-page-scroll restriction
applies to modal content, not long management pages: normal vertical page scrolling
is permitted. Horizontal page overflow remains forbidden, including horizontal
scroll containers. Background page content being taller than the viewport while a
modal is open does not itself violate the modal constraint. The voice dialog currently uses
`min(700px, calc(100dvh - 24px))`; this is not a universal height for every dialog.
Compact graph spacing and layouts responsively. Use deliberate accessible steps
or tabs for lengthy setup/diagnostics, not `overflow: hidden` to conceal content.
Test errors, populated controls, open popovers, and loading as well as the happy path.
Other viewport sizes still require usable access; the standard matrix is not proof
that arbitrary content or mobile keyboards have been verified.

Create, delete, and pipeline save show processing feedback. Errors stay in the
same dialog with the draft intact and an actionable message; success closes it.
Deletion confirmation names the agent. Block deletion of the current default and
bundled agents; removed-agent device assignments fall back to the default route.

### Browser device emulator

The Voice Assistant is a generic device, not a hardware replica. Put **Power** at
the upper right as a compact **Off | On** segmented switch. Center a microphone
and music-note button side by side below the face in both layouts. Both icons
use a 44 px touch target, a slash for their muted state, and an accessible
action label and pressed state. Sound Effects default on and persist in the
browser; they affect local cues only, not Pipeline or Live voice playback.
Power stays On while starting; switch
it off to cancel the existing browser enrollment.

When minimized on desktop or mobile, show only Power, the LED face and its
small muted **push** label, the microphone and sound effects controls, and a centered icon-only Expand Voice
Assistant button. Keep the full accessible action name (including Stop or
Cancel), and put agent selection, session status, and Chat in the expanded view.

Use the same small muted **push** label on the tactile center button in both
layouts. On desktop and mobile, the expanded face is 204 px across: a 112 px
cap inside a 46 px radial diffuser with a subtle inner lip and soft smoked
outer falloff. Keep the compact dock dimensions unchanged. Set twelve
virtual LEDs behind one recessed smoked diffuser, with no
individual dots or spill over the bezel. Keep the unlit channel visible in both
themes and layouts. Keep the diffuser dark while first powering on; show **Starting** in text.
The 1.5-second boot ripple follows the chime's scheduled onset after the first
authenticated connection, or starts silently when Sound Effects or the
browser-local Startup chime preference is off, or playback is unavailable.
Keep Startup chime under the current browser’s Devices → Device features, separate from the
assistant's Sound Effects control. Automatic reconnect keeps the red connecting scan
but does not replay the chime or ripple. Reserve the red scan for the device
socket. During WebRTC media setup, say **You can start speaking** once the
microphone is buffering audio; don't show a listening ring before input.
When the speech backend reports a cold-starting voice engine (`gpu_waking`),
show **Waking voice engine...** in the calm single-line status slot without a
red error banner or error blink, keep Power and **Cancel startup** operable so
the user can cancel cleanly, and clear the waking state automatically once
voice is ready or turned off.
Connection errors retain their error
indication during startup.
Startup and standby launch damped, concentric lake crests from seeded points
midway across the diffuser, shifting aqua → cerulean → violet → magenta.
Keep troughs dark; add a narrow refracted sheen ahead of each broader crest
and ease the wave train back into the unlit channel.
Standby leaves a quiet pause between impacts, about 3.55 seconds apart.
Retain the Pipeline rainbow sweep, organic Live wave, three purple processing
lobes, blue speaking, orange follow-up, magenta announcement, calm warm-gold
breathing orbit while waking the voice engine (pausing capture while preserving
the pre-wake utterance), steady red mute, and three red error blinks. Keep the state
readable in text without relying on the LEDs. Reserve a single line for the
header status and wheel state. Show **Idle** in the idle header. Wake-word
recognition runs without a visible readiness label; show the Chrome speech pack
callout only when needed. Truncate only visually; keep the full live status
text. With reduced motion, use steady channel colors and instant switch changes. Play
local boot and gesture feedback through the same volume and output-mute
controls as regular playback.

In Pipeline or Live hands-free, Action wakes an idle device, cancels processing,
or stops a reply. Thinking is Pipeline-only; Live shows its current listening,
speaking, announcement, or standby state. In idle or standby, wait 250 ms after the last pointer tap
to distinguish single, double, and triple presses; send a long press once
at 1 second while held. After 600 ms of an eligible hold, an amber arc shows
progress toward recognition. On recognition, blend Warm Fire (double press)
or Blue Fire (triple press) for 3.6 seconds, or Ember Nova (long press) for
5.5 seconds, over the current state using the recessed diffuser. Fire starts
at the full outer rim and carries tongues and sparks inward toward **push**.
Advect, churn, and cool the seeded heat field across 64 wrapped angles and
24 depth samples; blend it smoothly through the diffuser without a visible seam. Suppress
both the hold arc and gesture animation on error or with reduced motion.
An active turn stops without waiting for a gesture.
Keyboard and assistive activation invoke the primary action directly. Use the
push control itself for timed gestures. The microphone mute stops listening and disables wake, without
changing output volume. On-device **hey vauxr** is optional. When Chrome offers
an English speech pack, use the compact amber warning callout with an explicit
install button, visible progress, and Action as a fallback. Do not download
automatically. Keep the locally saved phrase editor behind a disclosure.
A receive-only Live announcement must not ask permission or claim to be
listening; its Action is **Stop reply**. In Standby, show that voice input
is paused. Keep the controls operable on narrow screens.

In the expanded assistant, keep two compact, stationary two-choice groups:
**Transport** (WebSocket | WebRTC) and **Voice Mode** (Pipeline | Live).
Place the Mic Mute, Sounds Mute, and **Hands-Free** toggle icon buttons in a
vertical rail along the right side of the centered device puck, aligned with the
bottom-right console toggle. Keep the same slots and hit targets
in both themes. Place groups side by side on standard phone widths so the
collapsed Chat and voice controls fit without modal scrolling. Live selects WebRTC and disables WebSocket; both WebRTC modes
select Hands-Free and disable the Hands-Free toggle. Returning to WebSocket restores its
saved interaction. Show the Pipeline wheel and thinking state over either
transport. Keep Log and Monitor in their existing pane.

Keep Chat collapsed by default. Use a themed disclosure heading with a small
rotating chevron in place of the native marker. On expansion, place the
transcript above the single-line composer. Use **You:** for spoken or typed input
and **Agent:** for replies. Scroll to the latest message on open
and follow updates only within 24 px of the bottom. Give the field the accessible
name **Message** and the placeholder **Message…**, with a paper-airplane submit
control inside. Enter submits except during text composition. Disable send for
blank text or a disconnected browser.

Use a fixed-size blue terminal icon rather than inline browser diagnostics.
Label it **Show log** or **Hide log** and accent hover, press, and open without
moving the control. Reserve the header status line when initially disconnected,
but leave it blank. Dock the
Log at the bottom of the center workspace on desktop, below the voice controls
on mobile. Use Log and Monitor tabs without changing the pane size. Keep Copy
and Clear on the Log tab and Close available on both. Auto-scroll only the
monospace log stream. In Monitor, use a compact graph on the raised panel
surface, with theme-aware Mic, Noise Floor and Speaking Gate traces and
tabular dBFS/lag readouts. Show a thin lag bar with a text state: green Filling, red Draining,
and neutral Holding or Idle. Keep the short rolling trace across tab changes;
leave gaps when the microphone is inactive. Reserve a fixed-size slot for a
SPEAKING pill beside the Lag readout, above its track. Let the Lag readout
span the row on narrow screens. Show the pill only while fresh microphone RMS
is above the quiet threshold. Keep the hidden pill out of the accessibility tree.
Do not add diagnostics to the main voice controls. Support pointer and
keyboard resizing at the top separator,
clamped to 160 px–60% of the viewport (less on very short screens). Return focus
to the toggle when closing.

### Agent identity and overflow menu

[AgentsPanel](web-client/src/components/AgentsPanel.tsx) has **no whole-row action**
and no identity editor modal. Keep the pencil immediately beside the name for
inline rename; the avatar itself opens a file/dropzone dialog. Preserve upload
validation, authenticated persistence, rename save/cancel/error, and reload behavior.
Large agent-type choices in Add Agent use the canonical OpenClaw logo and approved
Vauxr Support artwork, not generic substitute glyphs.

The current default agent shows only its Default pill, not a disabled duplicate
Default/Set as default action in the list or agent settings modal. Keep the
runtime identity, status pill and optional action in a compact wrapping row so
the non-default configuration form and its Save action remain within the modal.

Anchor the ⋯ menu below its trigger with a 6px gap; flip upward only when
the panel would clip the viewport (16px margin).

The ⋯ menu contains icon-led **Voice pipeline**, **Agent settings**, and
**Delete agent** actions. Use a comfortable raised panel: current width 252px,
viewport margin 16px, 48px rows, generous 12px icon/label gaps, quiet violet tint,
thin border, and soft elevation. Do not turn it into a tiny utility dropdown.

Disabled reasons belong in hover/focus/touch-accessible tooltips, not inline menu
prose. A disabled button needs a focusable wrapper and described reason. Position
pointer tooltips just to the right of the mouse cursor with a small gap, vertically
centered on it. Fall back left only when the right side would clip; clamp to the viewport.
Keyboard focus and touch use a viewport-clamped position beside the disabled action,
without requiring a mouse. Retain accessible descriptions and dismissal.
Escape/outside interaction dismisses the menu. Selecting an action closes it
before opening a dialog; return focus to the visible ⋯ trigger, not a hidden item.
If a close fade retains native `<details>` content, make it inert synchronously so
invisible controls cannot catch clicks or Tab during the animation.

### Settings navigation

Keep every section’s short tagline visible when selected and unselected, on both
desktop and mobile. On mobile, keep two columns, hide the chevrons, and let labels
and taglines wrap without horizontal overflow. Selection must not change the
height of a navigation item. Settings navigation is owner-driven; the
Voice Assistant does not change the selected section or highlight controls.

### Apps & Integrations pairing flow

**Settings → Apps & Integrations** is the single guided home for onboarding and
managing external connector runtimes (such as OpenClaw):

1. **Connector readiness:** Show managed connector plugin status inline and allow
   enabling a disabled connector directly in place without leaving the page.
2. **Install & approve pairing:** Provide one-click copy controls for the client
   install command and server origin beside the owner-approved enrollment code
   flow (`IntegrationEnrollment`).
3. **Connected integrations:** List paired external agents with status pills,
   inline **Rotate key** / **Revoke access** lifecycle actions, and an expandable
   **Manage offline integration by ID** disclosure for offline rotate/revoke.

**Settings → Plugins** stays focused on runtime plugin discovery, enable/disable,
capabilities, and plugin settings, with a direct **Pair in Apps & Integrations**
action on connector plugins. **Settings → General** hosts custom spoken pairing
messages (`PairingMessages`).

### Devices pairing and credential lifecycle

**Devices** hosts physical speaker onboarding and device credential lifecycle:

- **+ Add Device** opens a guided 3-step `<dialog>` modal (**Prepare** →
  **Verify code** → **Paired**) that fits without inner scrolling at 390px,
  768px, and 1366px in both themes, reconciles `/api/enrollment/v1/initiate`
  and `/api/enrollment/v1/approve` / `deny`, and returns focus to the trigger
  on close.
- A compact **Show offline devices** segmented toggle switch (reusing
  `.segmented-control--compact` geometry with `--radius-control` and two
  `28×22` rounded-rect slots, without `Off` / `On` text labels, off by
  default) toggles `GET /api/devices?include_offline=true` and renders
  paired-offline and retired devices inline in the main devices list with
  **Offline** and **Retired** status badges.
- Each expanded device card includes per-device **Device credentials** actions
  (**rotate**, **revoke**, **recover**); offline and retired device cards omit
  live-only audio, pipeline, and diagnostic controls.
- A **Credential updates** infobox renders at the top of the Devices screen
  when active or recent credential operations exist (with **Refresh status**
  and **Retry same operation** controls) and stays hidden when empty.

### Privacy and telemetry

Privacy & telemetry is the last section in Settings. Keep the summary “Help improve Vauxr with anonymous usage statistics” and its
exclusions together in the Usage telemetry card above the status and controls.
Do not repeat the summary in navigation or list report fields there. Document
the transport-IP limitation in the telemetry reference. Reporting is on by default without owner interaction. The
opt-out persists across restarts and environment disable takes precedence.
The wrapping JSON preview displays the exact serialized startup/queued body,
including only identifiers actually transmitted; no horizontal scroll container.
Use existing card, button, focus and theme treatments. Keep saving/error feedback
and a refresh path for uncertain outcomes. Label latency buckets as completed-session
duration, not provider latency. Disabled reporting clears queue and identity.

### Tabs, switches, and popovers

Use the shared icon-only Close button for modal, popover, Voice Assistant,
and Log dismissal. Center the symmetric 16 × 16 SVG in a square, zero-padding
button; hide the decorative SVG and keep the button’s accessible action name
and the surface’s focus-return behavior.

Use explicit selected/enabled/default states with text/icons as well as color.
Tabs support arrow-key navigation and Home/End; switches expose checked state and
keyboard activation. Keep at least one voice mode enabled and exactly one valid,
enabled default. Mark the default Pipeline/Live tab with a checkmark.

All toggle switches across the app use the canonical **compact segmented-control
switch** (`.segmented-control.segmented-control--compact`, `--radius-control`
rounded-rectangle track with `padding: 2px`, `gap: 2px`, `1px solid var(--line)`,
and two `28 × 22` rounded-rectangle `.segmented-option` slots whose active half
uses the accent selected state) rendered as a single `button[role="switch"]`
with `aria-checked` and `.focus-ring`. Omit `Off` / `On` text labels inside
the slots by default unless explicitly requested (such as Assistant Power).
This includes the **Share speaker identity with Live S2S** toggle in **Agent
Settings** (per-agent, on by default, controlling whether voice-identified
speaker names are forwarded to the configured OpenAI-compatible Live S2S
backend while keeping local speaker identification UI updates active).
Never use generic round/iOS-style pill checkboxes.

Small entity-local popovers contain labeled radio groups for provider, voice, or
model selection. Anchor to the activating label, fit the viewport, support keyboard
selection/Escape, and restore focus. Do not make users cross-reference controls in
a second provider form below the graph. Use existing hand-rolled primitives,
not a new Radix dependency.

### Voice pipeline graph

Reuse [AgentPipeline](web-client/src/components/AgentPipeline.tsx) and its
[styles](web-client/src/components/AgentPipeline.css) for Agents and Devices.
Pipeline mode has **one Voice Device left and one actual named Agent right**, with STT
and TTS stacked in the middle. Directed split/join paths are:

- Voice Device → Speech To Text → Agent.
- Agent → Text To Speech → Voice Device.
- In a device’s Live pipeline, show the effective output gain in dB and whether
  it is inherited or overridden. Save numeric edits explicitly and provide an
  action to restore the server default. Keep this separate from speaker volume.

Live uses Voice Device ⇄ Realtime Provider ⇄ Agent. Never duplicate endpoint nodes
on phone. Keep entity icons distinct and cohesive with the violet system.
Show an automatic **Local** or **Cloud** locality pill (derived from the endpoint
host/URL, never a manual toggle) on speech and model entries in Voice Pipeline
cards/popovers and Settings → Model & Voice providers, using the status-ok tint
for **Local** and the subtle accent tint for **Cloud**.
Provider connections in Settings → Model providers own connection + auth once
and attach zero or more typed models (`LLM`, `STT`, `TTS`, `Live`) via
**Refresh models** or manual **+ Add model**; Voice Pipeline popovers filter
strictly by model kind.
Enabled/Default controls live inside the graph box, not in an extra switch strip.
Only the provider/entity label opens its mini-editor; no clickable card border or
invisible card-sized hit box.

The **existing TTS speaker icon itself** plays/stops a sample through the connected
browser voice client. No extra Test button. Keep it visible but disabled with a
reason when disconnected. Never test on a physical device or silently save a voice
selection. Stop state stays inside the icon; playback status below the label must
not move the label or graph. Preserve cancellation and error feedback. A browser
play promise is not evidence that a human heard the audio.

Keep **Save pipeline configuration** at the bottom of the Agents dialog; it saves
all dialog edits. Runtime connection/configuration/default routing and technical
provenance belong in the separate **Agent settings** dialog, not this graph.
When an agent plugin declares one or more `agent_target` fields in its instance
settings schema, render bidirectional downstream target node(s) to the right of
the Agent node with an anchored entity popover to select or clear each target
(excluding self).
Device overrides remain subordinate to agent assignment; label inherited routing
**Use default agent (<name>)**. Metrics must show real telemetry and timeframe,
never invented history or synthetic counters.

Theme changes apply ink and surfaces atomically; suppress transitions for the
first painted theme frame, then restore ordinary hover/focus motion. Primary
gradient stops use the named `action-*` RGB tokens. Management and avatar
tints derive from the theme-aware accent ramps rather than extra violet literals.
The voice orb retains its pale-violet stops as `voice-*` tokens; the volume track
uses accent/neutral ramps. Voice Assistant status labels must retain AA contrast.

### Motion and interaction

Use short, restrained opacity/color/shadow transitions to clarify state, not decorate
layout: surfaces/status about 160ms, native menu fade 140ms, primary gradient/shadow
about 200ms. No positional hover or press movement. Maintain layout during loading,
save feedback, and audio playback.

Anchored popovers and overlays use the shared macOS-style motion tokens defined in
`web-client/src/index.css` (`--motion-overlay-ease-in: cubic-bezier(0.16, 1, 0.3, 1)`,
`--motion-overlay-ease-out: cubic-bezier(0.4, 0, 1, 1)`, `--motion-overlay-enter-ms: 200ms`,
`--motion-overlay-exit-ms: 140ms`): enter with a non-overshooting scale `0.94 -> 1`,
subtle vertical lift (`-6px -> 0`), and opacity fade from the anchor edge; exit with
scale `1 -> 0.96`, `0 -> -4px`, opacity fade, and `pointer-events: none`. Always
measure unscaled `offsetHeight` (not mid-animation `getBoundingClientRect()`) when
clamping animated overlays to the viewport.

Honor `prefers-reduced-motion` throughout, including pseudo-elements such as
`::details-content` and `::backdrop`; a universal element selector alone misses
those. Do not delay interaction safety until an animation finishes.

### Review and verification

Before opening/updating a PR, run `npm run design:lint -w web-client` (or `npx @google/design.md lint DESIGN.md`); CI runs the same lightweight format check. Keep YAML tokens synchronized with `web-client/src/index.css` and `web-client/tailwind.config.js`. Light ramps inherit unspecified dark entries; semantic aliases `primary`, `bg`, `surface`, and `surface-2` must not introduce a second palette. `npx @google/design.md export --format json-tailwind DESIGN.md` can help compare values; do not replace the existing variable-backed Tailwind config with generated static colors.

For each UI pass: inspect desktop/phone light/dark screenshots and the actual diff,
then run focused tests for touched components, affected browser flows, and the
[every-modal no-overflow matrix](e2e/modal-layout.spec.ts). Check keyboard/focus,
visible disabled reasons, loading/error states, reload persistence, and graph
geometry. [Menu/motion checks](e2e/agent-menu-motion.spec.ts) cover retained-menu
focus, tooltips, and stationary primary actions.

For each in-scope Nova test iteration, first run a quick build/start smoke, focused
checks for touched behavior, and a short affected-UI review. Deploy promptly when
smoke passes; pending full design/E2E/CI does not block this test deployment.
Verify exact deployed source/assets, health, and configuration/data preservation.
Then complete design review and `scripts/design-check.mjs` before final acceptance;
the full browser suite and CI run once per PR update in CI, not duplicated locally.
A smoke deployment is not full acceptance or merge clearance. Keep failures and
unverified live rendering explicit. Fix, smoke, and redeploy changed code; do not
redeploy unchanged code solely for a test rerun.

Preserve bounded gate histories, including the prior completed round 3/3. Attempts
are counted per commit in Git worktree metadata, including interrupted attempts,
at most three. Do not reset exhausted counters or silently start a fourth repair
round. A newly requested behavior is a distinct identified candidate, not proof
that a previous gate covered it. Missing design evidence or FAIL blocks final
acceptance, not an otherwise passing authorized Nova smoke deployment. WARN is
incomplete analysis or a review limitation, not a proven pass. Report actual live
revision separately from newer unpublished or documentation-only commits.

## Do's and Don'ts

- Do update DESIGN.md in the same PR as UI changes and check tokens against CSS and Tailwind.
- Do use label-only mini-editor triggers, accessible disabled-reason tooltips, and fixed-height centered loading.
- Do review the actual diff and screenshots against DESIGN.md and the current spec before each deploy.
- No duplicate page headings, whole-row Agent click targets, or identity-only editor.
- No duplicated graph endpoints, wrong arrow directions, extra TTS Test button,
  bordered entity hit boxes, or redundant provider form below the graph.
- No inner modal scrollbar at standard sizes, hidden clipping, collapsing loading
  footprint, or visible “Loading …” placeholder.
- No positional lift/scale, gratuitous animation, or ignored reduced-motion setting.
- No inline disabled-reason clutter, inaccessible disabled hints, or focus returned
  into a closed menu.
- No simulated persistence/audio/telemetry presented as real behavior; no framework
  replacement, unapproved runtime rearchitecture, or claim of untested acceptance.

Agents refinements: Add Agent lives inside the page heading, above its original divider. The blue-pencil name editor uses approximately 40ch of text space (shrinking on phones), accepts up to 200 characters, and retains save/cancel. Default bundled Support is removable when inactive; other bundled agents stay protected. Bundled Support receives catalog artwork when missing without replacing custom avatars. Newly added Vauxr Support agents persist their packaged catalog avatar independently of the server working directory and can be removed with the React confirmation dialog; active defaults and other bundled agents remain protected. Integration denial uses a nested React confirmation dialog with cancellation, Escape isolation and focus restoration.

Long agent names retain their full stored/accessibility text and hover title; voice-pipeline headings ellipsize to one line and graph endpoint labels clamp to two lines so neither can overlap graph actions or Save.

Agent overflow actions use native currentColor SVGs at the shared 20px size: Voice pipeline is a wide flanged warp pipe; Agent settings combines two gears with circular loop arrows. Labels, focus behavior and actions remain unchanged in both themes.

Agents places Add Agent beside the page title in a single centered header row on phone and desktop, above the description and visible divider.

### Agent selection and wake words

Device details use wrapping avatar tiles with native checkboxes to configure Available agents. Only selected tiles show a Default control, and only when there is more than one selection. The Voice pipeline opens below the tiles in a dialog showing the effective Pipeline or Live configuration.

The green Talk button on an agent row opens Voice Assistant for that agent without powering it on. The assistant header shows the current agent’s avatar and name as display-only identity, with a fixed-height reserved slot below for the recognized human’s compact avatar and name (zero vertical layout shift when idle or unknown). Configure each agent’s browser-local Wake word from its overflow menu; wake detection listens for the current agent’s phrase only.

### Owner setup and login screen

[OwnerGate](web-client/src/auth/OwnerGate.tsx) uses a dark editorial split frame on desktop (portrait Marianne artwork paired with the Vauxr wordmark and form) and a compact 16:9 widescreen banner above the form on narrow screens, with dark scrim framing and zero horizontal overflow. Keep the screen state-aware with one primary submit action per form so Enter submits the active step: **Claim server** (`vauxr owner claim`) when unclaimed, **Sign in** with a secondary **Lost access?** disclosure (`vauxr owner recover`) when claimed, and a generated-token save step with Copy, **I saved this in my password manager**, and **Discard**. Keep the LAN HTTP notice as a compact expandable `<details>` callout and link **Setup guide** to `https://vauxr.ai/docs/start`.

### Humans and voiceprint enrollment

The **Humans** navigation destination sits directly below **Agents** and reuses the Agents list row language: avatar button opening an upload/remove modal, inline pencil rename, voiceprint status pill, and ⋯ overflow menu (**Enroll voice** / **Re-enroll voice**, **Clear voiceprint** with an accessible disabled-reason tooltip when none is enrolled, and **Delete human**). **+ Add Human** sits beside the page title in the same header row as Agents. The **Enroll voice** modal records guided phrases from the browser microphone with step progress and discards raw audio after saving L2-normalized embeddings.

### Sidebar brand wordmark and favicon

The primary sidebar header renders the inline chiseled block `VAUXR` vector wordmark inside the sidebar `<h1>` (preserving the accessible heading name `Vauxr`), using `--brand-start`/`--brand-end` for the gradient foreground and `--brand-shadow` for the offset chiseled outline (`55%` opacity in dark mode, opaque lavender in light mode), paired with a single-line monospace `open-source voice gateway` subtitle in `--brand-tagline` (WCAG AA compliant in both themes). The browser favicon (`web-client/public/favicon.svg`) uses the matching chiseled `V` emblem on a dark rounded squircle.
