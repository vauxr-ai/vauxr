import { closeAgentDetail } from "./auth-fixture";
import { openIntegrations, openSettings } from "./auth-fixture";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import type { Page } from "@playwright/test";
import {
  test,
  expect,
  login,
  requestIntegration,
  save,
  client,
  native,
  pairDevice,
  socket,
} from "./auth-fixture";
const artifacts = process.env.VAUXR_B2_ARTIFACT_DIR;
// Explicit captures only after owner login; never capture credential/setup pages.
async function screenshot(page: Page, name: string) {
  if (!artifacts) return;
  mkdirSync(artifacts, { recursive: true });
  await page.screenshot({ path: resolve(artifacts, `${name}.png`) });
}

test("B2 keeps administration independent, browser ownership stable, and microphone explicit", async ({
  page,
  server,
}) => {
  await page.addInitScript(() => {
    (window as any).micCalls = 0;
    navigator.mediaDevices.getUserMedia = async () => {
      (window as any).micCalls++;
      throw new DOMException("Test permission denial", "NotAllowedError");
    };
  });
  await login(page, server);
  await expect(
    page.getByRole("button", { name: "Expand Voice Assistant" }),
  ).toBeVisible();
  for (const name of ["Devices", "Settings", "Agents"])
    await page.getByRole("button", { name, exact: true }).click();
  expect(await page.evaluate(() => (window as any).micCalls)).toBe(0);
  let sockets = 0;
  page.on("websocket", () => sockets++);
  await closeAgentDetail(page);
  await page
    .getByRole("switch", { name: "Power", checked: false })
    .click();
  const talk = page.getByRole("complementary", { name: "Talk panel" });
  const handsFree = talk.getByRole("button", { name: "Hands-Free" });
  await expect(handsFree).toBeEnabled();
  if ((await handsFree.getAttribute("aria-pressed")) === "true") await handsFree.click();
  expect(sockets).toBe(1);
  expect(await page.evaluate(() => (window as any).micCalls)).toBe(0);
  for (const name of ["Devices", "Settings", "Agents"]) {
    await page.getByRole("button", { name, exact: true }).click();
    await expect(
      talk.getByRole("button", { name: "Hold to Talk" }),
    ).toBeEnabled();
  }
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Devices", exact: true }).click();
  const device = page.locator("main li").first();
  await device.getByRole("button").first().click();
  await device.getByLabel("Double press action").selectOption("command");
  await expect(device.getByLabel("Double press command")).toHaveValue("mute");
  await device.getByRole("button", {name:"Edit device name"}).click();
  await device
    .getByLabel("Device name", { exact: true })
    .fill("Browser acceptance device");
  await device.getByLabel("Device name", { exact: true }).blur();
  await expect(
    device.getByRole("heading", { name: /^Browser acceptance device/ }),
  ).toBeVisible();
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Agents", exact: true }).click();
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Devices", exact: true }).click();
  await page.getByText("Browser acceptance device", { exact: true }).click();
  await expect(page.getByLabel("Double press command")).toHaveValue("mute");
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Collapse Voice Assistant" }).click();
  await expect(
    talk.getByRole("button", { name: "Hold to Talk" }),
  ).toBeVisible();
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Expand Voice Assistant" }).click();
  expect(sockets).toBe(1);
  const button = talk.getByRole("button", { name: "Hold to Talk" });
  await button.dispatchEvent("mousedown");
  await expect
    .poll(() => page.evaluate(() => (window as any).micCalls))
    .toBe(1);
  await expect(
    page.getByRole("alert").filter({ hasText: "Microphone capture failed" }),
  ).toBeVisible();
  await button.dispatchEvent("mouseup");
  await page.getByRole("switch", { name: "Power", checked: true }).click();
});

test("B2 themes, reserved desktop assistant, phone focus and authenticated screenshots", async ({
  page,
  server,
}) => {
  await login(page, server);
  await page.emulateMedia({ reducedMotion: "reduce" });
  const appearance = page.getByLabel("Appearance");
  for (const viewport of [
    { width: 1366, height: 900 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(viewport);
    for (const theme of ["light", "dark", "system"]) {
      await page.emulateMedia({ colorScheme: "dark" });
      await appearance.selectOption(theme);
      await expect(page.locator("html")).toHaveAttribute(
        "data-theme",
        theme === "system" ? "dark" : theme,
      );
      const size = viewport.width > 760 ? "desktop" : "phone";
      await screenshot(page, `${size}-${theme}-agents`);
      await closeAgentDetail(page);
      await page
        .getByRole("button", { name: "Expand Voice Assistant" })
        .click();
      if (size === "desktop") {
        const main = await page.getByRole("main").boundingBox();
        const assistant = await page
          .getByRole("region", { name: "Voice Assistant", exact: true })
          .boundingBox();
        expect(main!.x + main!.width).toBeLessThanOrEqual(assistant!.x);
      } else {
        expect(
          await page
            .getByRole("main")
            .evaluate((el) => (el as HTMLElement).inert),
        ).toBe(true);
        const power = page.getByRole("switch", { name: "Power", checked: false });
        const close = page.getByRole("button", { name: "Collapse Voice Assistant" });
        await close.focus();
        await page.keyboard.press("Shift+Tab");
        await expect(power).toBeFocused();
        await page.keyboard.press("Shift+Tab");
        await expect(
          page.getByRole("button", { name: "Show log", exact: true }),
        ).toBeFocused();
        await page.keyboard.press("Tab");
        await expect(power).toBeFocused();
        await page.keyboard.press("Tab");
        await expect(close).toBeFocused();
      }
      await screenshot(page, `${size}-${theme}-assistant`);
      await page.keyboard.press("Escape");
      await expect(
        page.getByRole("button", { name: "Expand Voice Assistant" }),
      ).toBeFocused();
      expect(
        await page
          .getByRole("main")
          .evaluate((el) => (el as HTMLElement).inert),
      ).toBe(false);
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      ).toBe(true);
    }
  }
  await page.setViewportSize({ width: 1366, height: 900 });
  await closeAgentDetail(page);
  await page
    .getByRole("switch", { name: "Power", checked: false })
    .click();
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Devices", exact: true }).click();
  await page.locator("main li").first().getByRole("button").first().click();
  await expect(
    page.getByRole("region", { name: "Available agents", exact: true }),
  ).toBeVisible();
  for (const size of ["desktop", "phone"]) {
    await page.setViewportSize(
      size === "desktop"
        ? { width: 1366, height: 900 }
        : { width: 390, height: 844 },
    );
    for (const theme of ["light", "dark", "system"]) {
      if (size === "phone") await page.keyboard.press("Escape");
      await appearance.selectOption(theme);
      if (size === "phone") {
        await screenshot(page, `${size}-${theme}-device`);
        expect(
          await page
            .getByRole("main")
            .evaluate((el) => el.scrollWidth <= el.clientWidth),
        ).toBe(true);
        await closeAgentDetail(page);
        await page
          .getByRole("button", { name: "Expand Voice Assistant" })
          .click();
      }
      await screenshot(page, `${size}-${theme}-device-assistant`);
    }
  }
  await page.keyboard.press("Escape");
  await page.reload();
  await expect(appearance).toHaveValue("system");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("phone devices panel wraps long device identities without horizontal scrolling", async ({
  page,
  server,
}) => {
  await login(page, server);
  const deviceId = "device_" + "0123456789abcdef".repeat(4);
  await page.route("**/api/devices", (route) => route.fulfill({
    json: [{ id: deviceId, name: "Living room speaker", state: "connected", lastSeen: "2026-01-01T12:00:00Z", config: {} }],
  }));
  await page.setViewportSize({ width: 390, height: 844 });
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Devices", exact: true }).click();
  const card = page.locator("main li").first();
  await card.getByRole("button").first().click();
  const credentials = card.getByRole("region", { name: "Device credentials" });
  await expect(credentials.getByText(deviceId, { exact: false })).toBeVisible();
  await expect(credentials.getByRole("button", { name: "recover device", exact: true })).toBeVisible();
  for (const region of [page.getByRole("main"), credentials]) {
    expect(await region.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  }
});

test("Settings manages real webhook configuration without voice", async ({
  page,
  server,
}) => {
  await login(page, server);
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await openSettings(page,"Webhooks");
  await page.getByRole("button", { name: "Add webhook" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Acceptance action");
  await page
    .getByLabel("URL", { exact: true })
    .fill("http://127.0.0.1:9/action");
  await page.getByLabel("JSON body").fill('{"action":"test"}');
  await page.getByRole("button", { name: "Create", exact: true }).click();
  const row = page
    .locator("main li")
    .filter({ hasText: "Acceptance action" })
    .first();
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Duplicate", exact: true }).click();
  await expect(page.locator("main li")).toHaveCount(2);
  await row.getByRole("button", { name: "Edit", exact: true }).click();
  const editor = page
    .locator("main li")
    .filter({ has: page.getByRole("button", { name: "Save", exact: true }) });
  await expect(editor.getByRole("textbox").first()).toHaveValue(
    "Acceptance action",
  );
  await editor.getByRole("textbox").first().fill("Renamed action");
  await editor.getByRole("button", { name: "Save", exact: true }).click();
  const renamed = page.locator("main li").filter({ hasText: "Renamed action" });
  await expect(renamed).toBeVisible();
  await renamed.getByRole("button", { name: "Delete", exact: true }).click();
  await renamed.getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(page.locator("main li")).toHaveCount(1);
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Agents", exact: true }).click();
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await openSettings(page,"Webhooks");
  await expect(page.locator("main li")).toHaveCount(1);
  await expect(
    page.getByRole("switch", { name: "Power", checked: false }),
  ).toBeVisible();
});

test("agent names persist independently of shared routing and credentials", async ({
  page,
  context,
  server,
}) => {
  test.setTimeout(60000);
  await login(page, server);
  const { request, secret } = await requestIntegration(
    server,
    "Household helper",
  );
  const enrollment = page.getByRole("region", {
    name: "Integration enrollment",
    exact: true,
  });
  await openIntegrations(page);
  await enrollment.getByRole("button", { name: "Refresh integration requests", exact: true }).click();
  const requestRow = enrollment.getByRole("region", {
    name: `Integration request ${request.request_id}`,
    exact: true,
  });
  await requestRow
    .getByLabel("Integration matching code")
    .fill(request.user_code);
  await requestRow.getByRole("checkbox").check();
  await requestRow.getByText("Approve matching integration").click();
  const delivery = await client(server, "deliver", secret);
  save(server, delivery.credential);
  await client(server, "ack", {
    ...secret,
    credential: delivery.credential,
    saved: true,
  });
  await openIntegrations(page);
  await enrollment.getByRole("button", { name: "Refresh integration requests", exact: true }).click();
  await closeAgentDetail(page);
  await page.getByRole("button", {name:"Agents",exact:true}).click();
  await page.getByRole("button", {name: "Refresh agents", exact: true}).click();
  await page
    .locator("main li")
    .filter({ hasText: "Household helper" })
    .getByText("Set as default", { exact: true })
    .click();
  await page.getByRole("dialog", { name: "Set default agent", exact: true }).getByRole("button", { name: "Set as default", exact: true }).click();
  const detail = page.locator(`main li[data-agent-id="${request.agent_id}"]`);
  await detail.getByRole("button", {name:"Edit agent name"}).click();
  await detail.getByLabel("Agent name").fill("Kitchen guide");
  await detail.getByRole("button", { name: "Save name" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Agent name saved." })).toHaveText("Agent name saved.");
  await expect(detail.getByRole("heading", { name: "Kitchen guide", exact: true })).toBeVisible();
  const endpoint = `${server.origin}/api/agents/${request.agent_id}`;
  expect(
    (
      await context.request.patch(endpoint, {
        data: { name: "Denied" },
        headers: { Origin: server.origin },
      })
    ).status(),
  ).toBe(403);
  expect(
    (await native(server, "/api/agents", undefined, delivery.credential))
      .status,
  ).toBe(403);
  const device = await pairDevice(server, delivery.credential);
  const speaker = await socket(server, "/ws", {
    type: "hello",
    device_id: device.device_id,
    token: device.device_token,
  });
  try {
    await closeAgentDetail(page);
    await page.getByRole("button", { name: "Expand Voice Assistant" }).click();
    await screenshot(page, "populated-agent-detail");
    await closeAgentDetail(page);
    await page.getByRole("button", { name: "Devices", exact: true }).click();
    await page.getByText(device.device_id, { exact: true }).first().click();
    await page.getByRole("button", {name:"Edit device name"}).click();
    await page.getByLabel("Device name", { exact: true }).fill("Kitchen speaker");
    await page.getByLabel("Device name", { exact: true }).blur();
    await expect(page.getByText("Viewing Kitchen speaker", { exact: true })).toHaveCount(0);
    await expect(page.getByText(/Browser conversation route/)).toHaveCount(0);
    for (const theme of ["light", "dark"]) {
      await page.getByLabel("Appearance").selectOption(theme);
      await screenshot(page, `populated-device-${theme}-desktop`);
      await page.keyboard.press("Escape");
      await page.setViewportSize({ width: 390, height: 844 });
      await screenshot(page, `populated-device-${theme}-phone`);
      await closeAgentDetail(page);
      await page
        .getByRole("button", { name: "Expand Voice Assistant" })
        .click();
      await screenshot(page, `populated-device-${theme}-phone-voice`);
      await page.keyboard.press("Escape");
      await page.setViewportSize({ width: 1366, height: 900 });
      await closeAgentDetail(page);
      await page
        .getByRole("button", { name: "Expand Voice Assistant" })
        .click();
    }
    // A remote owner update is observed without a local activation event.
    const session = await (
      await context.request.get(server.origin + "/api/auth/session")
    ).json();
    const renamed = await context.request.patch(endpoint, {
      data: { name: "Remote guide" },
      headers: { Origin: server.origin, "X-CSRF-Token": session.csrf_token },
    });
    expect(renamed.status()).toBe(200);
    await expect(
      page.getByRole("region", { name: "Voice Assistant", exact: true })
        .getByRole("heading", { name: "Remote guide", exact: true }),
    ).toBeVisible({ timeout: 35000 });
    const agents = await (
      await context.request.get(server.origin + "/api/agents")
    ).json();
    expect(
      agents.find((agent: any) => agent.id === request.agent_id).active,
    ).toBe(true);
    await server.restart();
    await page.reload();
    await page.getByRole("button", { name: "Agents", exact: true }).click();
    await expect(page.getByRole("main")).toBeVisible();
    await expect(page.getByRole("heading", {name:"Remote guide", level:3, exact:true})).toBeVisible();
  } finally {
    speaker.ws.close();
  }
});

test("collapsed voice dock reports pending transport and explicit cancellation", async ({
  page,
  server,
}) => {
  let connection: any;
  await page.routeWebSocket(/\/device$/, (socket) => {
    connection = socket;
    socket.onMessage(() => {});
  });
  await login(page, server);
  await closeAgentDetail(page);
  await page
    .getByRole("switch", { name: "Power", checked: false })
    .click();
  await expect(page.locator(".assistant-header [role=status]")).toHaveCount(0);
  await expect(page.locator(".emulator-state")).toHaveText("Starting");
  await closeAgentDetail(page);
  await page.getByRole("button", { name: "Collapse Voice Assistant" }).click();
  await expect(
    page.getByRole("switch", { name: "Power", checked: true }),
  ).toHaveAccessibleDescription("Starting; switch off to cancel");
  connection.send(JSON.stringify({ type: "hello" }));
  await expect(page.locator(".emulator-state")).toBeHidden();
  await expect(
    page.getByRole("button", { name: "Action: Wake device" }),
  ).toBeEnabled();
  await page.getByRole("switch", { name: "Power", checked: true }).click();
  await expect(
    page.getByRole("switch", { name: "Power", checked: false }),
  ).toBeVisible();
});
