import { openIntegrations, closeAgentDetail } from "./auth-fixture";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { test, expect, login, requestIntegration, client } from "./auth-fixture";

const artifacts = process.env.VAUXR_ASSISTANT_ARTIFACT_DIR;
for (const width of [375, 390, 1366]) for (const theme of ["light", "dark"]) {
  test(`direct assistant settings ${width} ${theme}`, async ({ page, server }) => {
    test.setTimeout(60000);
    await page.setViewportSize({ width, height: 844 });
    await page.addInitScript(() => {
      (window as any).micCalls = 0;
      navigator.mediaDevices.getUserMedia = async () => {
        (window as any).micCalls++;
        throw new DOMException("Fixture microphone denied", "NotAllowedError");
      };
    });
    await login(page, server);
    await page.getByLabel("Appearance").selectOption(theme);
    const { request, secret } = await requestIntegration(server, "Household assistant with a long visible name");
    const enrollment = page.getByRole("region", { name: "Integration enrollment", exact: true });
    await openIntegrations(page);
    await enrollment.getByRole("button", { name: "Refresh integration requests", exact: true }).click();
    const row = enrollment.getByRole("region", { name: `Integration request ${request.request_id}`, exact: true });
    await row.getByLabel("Integration matching code").fill(request.user_code);
    await row.getByRole("checkbox").check();
    await row.getByText("Approve matching integration").click();
    const delivery = await client(server, "deliver", secret);
    await client(server, "ack", { ...secret, credential: delivery.credential, saved: true });
    await page.getByRole("button", {name:"Agents",exact:true}).click();
    await page.getByRole("button", {name: "Refresh agents", exact: true}).click();
    let sockets = 0;
    page.on("websocket", () => sockets++);
    await closeAgentDetail(page);
    const assistant = page.locator("#voice-assistant");
    await page.getByRole("button", {name:"Talk with Household assistant with a long visible name",exact:true}).click();
    const power = assistant.getByRole("switch", {name:"Power", checked:false});
    await expect(power).toBeVisible();
    await expect(assistant.getByRole("button", {name:"Collapse Voice Assistant"})).toBeFocused();
    expect(sockets).toBe(0);
    expect(await page.evaluate(() => (window as any).micCalls)).toBe(0);
    const selected = page.waitForResponse(response => response.request().method() === "PATCH" && /\/api\/devices\/[^/]+\/speech$/.test(new URL(response.url()).pathname));
    await power.click();
    expect((await selected).ok()).toBeTruthy();
    await expect(assistant.locator(".assistant-route h2")).toHaveText("Household assistant with a long visible name");
    const push = assistant.getByRole("button", { name: /^(Action: Wake device|Hold to Talk)$/ });
    await expect(push).toHaveText("push");
    const labelStyle = () => push.evaluate(button => {
      const { color, fontSize, fontWeight } = getComputedStyle(button);
      return { color, fontSize, fontWeight };
    });
    const expandedLabelStyle = await labelStyle();
    await assistant.getByRole("button", { name: "Collapse Voice Assistant", exact: true }).click();
    await expect(assistant.getByRole("heading")).toHaveCount(0);
    await expect(assistant.getByRole("combobox", {name:"Conversation agent"})).toHaveCount(0);
    await expect(assistant.getByText("Chat", { exact: true })).toBeHidden();
    await expect(assistant.getByRole("button")).toHaveCount(5);
    await expect(assistant.getByRole("switch")).toHaveCount(1);
    await expect(assistant.getByRole("switch", { name: "Power", checked: true })).toBeVisible();
    const mic = assistant.getByRole("button", { name: "Mute microphone", pressed: false });
    const sfx = assistant.getByRole("button", { name: "Disable sound effects", pressed: true });
    await expect(mic).toBeEnabled();
    await expect(sfx).toBeEnabled();
    await expect(push).toHaveText("push");
    expect(await labelStyle()).toEqual(expandedLabelStyle);
    const expand = assistant.getByRole("button", { name: "Expand Voice Assistant" });
    await expect(expand.locator('svg[aria-hidden="true"]')).toBeVisible();
    const bounds = await assistant.boundingBox();
    const [face, micBox, sfxBox] = await Promise.all([
      assistant.locator(".emulator-face").boundingBox(), mic.boundingBox(), sfx.boundingBox(),
    ]);
    expect(face).toMatchObject({ width: 62, height: 62 });
    expect(micBox).toMatchObject({ width: 44, height: 44 });
    expect(sfxBox).toMatchObject({ width: 44, height: 44, y: micBox!.y });
    expect(micBox!.y).toBeGreaterThanOrEqual(face!.y + face!.height);
    expect(sfxBox!.x).toBeGreaterThanOrEqual(micBox!.x + micBox!.width);
    // The compact dock now reserves a second row for the two icon buttons.
    expect(bounds!.height).toBeLessThanOrEqual(122);
    expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(width);
    expect(await assistant.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
    if (artifacts) {
      mkdirSync(artifacts, { recursive: true });
      await assistant.screenshot({ path: resolve(artifacts, `voice-dock-${width}-${theme}.png`) });
    }
    const detail = page.locator(`main li[data-agent-id="${request.agent_id}"]`);
    await detail.getByRole("button", { name: "Edit agent name", exact: true }).click();
    await detail.getByLabel("Agent name", { exact: true }).fill("Kitchen helper");
    const geometry = await detail.evaluate(element => {
      const rect = element.getBoundingClientRect(), style = getComputedStyle(element);
      return { left: rect.left + parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft),
        right: rect.right - parseFloat(style.borderRightWidth) - parseFloat(style.paddingRight),
        fields: [...element.querySelectorAll("select, input")].map(field => {
          const box = field.getBoundingClientRect(); return { left: box.left, right: box.right };
        }) };
    });
    for (const field of geometry.fields) {
      expect(field.left).toBeGreaterThanOrEqual(geometry.left - 1);
      expect(field.right).toBeLessThanOrEqual(geometry.right + 1);
    }
    const button = detail.getByRole("button", { name: "Save name", exact: true });
    await button.scrollIntoViewIfNeeded();
    expect(await button.evaluate(element => {
      const rect = element.getBoundingClientRect();
      return element.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
    })).toBe(true);
    if (artifacts) {
      mkdirSync(artifacts, { recursive: true });
      await page.screenshot({ path: resolve(artifacts, `assistant-${width}-${theme}-edit.png`) });
    }
    await button.click();
    await expect(detail.getByRole("heading", { name: "Kitchen helper", exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await page.getByRole("button", { name: "Devices", exact: true }).click();
    await page.getByRole("button", { name: "Agents", exact: true }).click();
    expect(sockets).toBe(1);
    expect(await page.evaluate(() => (window as any).micCalls)).toBe(0);
    if (artifacts) await page.screenshot({ path: resolve(artifacts, `assistant-${width}-${theme}-saved.png`) });
    await closeAgentDetail(page);
    await page.getByRole("button", { name: "Expand Voice Assistant", exact: true }).click();
    await expect(assistant.locator(".assistant-route h2")).toHaveText("Kitchen helper");
    await page.getByRole("switch", { name: "Power", checked: true }).click();
    await closeAgentDetail(page);
    await page.getByRole("switch", { name: "Power", checked: false }).click();
    await expect.poll(() => sockets).toBe(2);
    expect(await page.evaluate(() => (window as any).micCalls)).toBe(0);
  });
}
