import { talkWithAgent } from "./auth-fixture";
import {openAgentAction} from "./auth-fixture";
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { test, expect, login, closeAgentDetail } from "./auth-fixture";
for (const width of [390, 1366]) test(`built-in Support is independent and honest without runtime at ${width}`, async ({ page, server }) => {
  await page.setViewportSize({width, height: 900});
  await page.addInitScript(() => {
    (window as any).micCalls = 0;
    navigator.mediaDevices.getUserMedia = async () => { (window as any).micCalls++; throw Error("Mic must stay off"); };
  });
  await login(page, server);
  await openAgentAction(page, "Runtime settings for Vauxr Support");
  const diagnostics = page.getByRole("dialog", {name:"Agent runtime settings", exact:true});
  const setup = diagnostics.getByRole("region", {name:/^(Support runtime|Agent model runtime)$/, exact:true});
  await expect(setup).toContainText("Setup needed");
  await expect(setup.getByRole("combobox")).toHaveValue("");
  await closeAgentDetail(page);
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  const companion = page.locator("#voice-companion");
  await expect(page.getByRole("switch", {name: "Power", checked: true})).toBeVisible();
  await expect(page.getByRole("button", { name: "Collapse Voice Assistant" })).toBeVisible();
  await talkWithAgent(page, "vauxr-support");
  const input = companion.getByRole("textbox", { name: "Message" });
  const send = companion.getByRole("button", { name: "Send text", exact: true });
  await expect(input).toBeHidden();
  await companion.getByText("Chat", { exact: true }).click();
  await expect(input).toHaveAttribute("type", "text");
  await expect(send).toBeDisabled();
  await input.fill("  ");
  await expect(send).toBeDisabled();
  await input.fill("Explain setup");
  const stream = await companion.getByRole("list", { name: "Conversation transcript" }).boundingBox();
  const field = await input.boundingBox();
  expect(stream!.y + stream!.height).toBeLessThanOrEqual(field!.y);
  if (width === 390) await input.press("Enter");
  else await send.click();
  await expect(companion.getByText("You: Explain setup", { exact: true })).toBeVisible();
  await expect(companion.getByLabel("Agent text response")).toContainText(/^Agent: .*needs setup/);
  expect(await page.evaluate(() => (window as any).micCalls)).toBe(0);
  await page.screenshot({path:`/tmp/vauxr-support-${width}.png`, fullPage:true});
  await server.restart();
  await page.reload();
  await expect(page.getByRole("heading", {name:"Vauxr Support", level:3, exact:true})).toBeVisible();
});


test("pipeline model radio selection persists through the authenticated runtime API and restart", async ({page, server}) => {
  writeFileSync(resolve(server.data, "provider-settings.json"), JSON.stringify({version:1, speech_auth:{}, profiles:[
    {id:"pipeline-local", name:"Pipeline local model", provider:"ollama", endpoint:"http://127.0.0.1:1", model:"fixture-model", auth:"none"},
  ]}));
  await login(page, server);
  await openAgentAction(page, "Voice pipeline for Vauxr Support");
  await page.getByRole("button", {name:"Edit Vauxr Support",exact:true}).click();
  const entity = page.getByRole("dialog", {name:"Vauxr Support settings",exact:true});
  await entity.getByRole("radio", {name:/Pipeline local model/}).check();
  expect(await (await page.request.get(`${server.origin}/api/local-agents/vauxr-support/runtime`)).json()).not.toHaveProperty("profile_id", "pipeline-local");
  await page.keyboard.press("Escape");
  const runtimeWrite = page.waitForResponse(response => response.url().endsWith("/api/local-agents/vauxr-support/runtime") && response.request().method()==="POST");
  await page.getByRole("button", {name:"Save pipeline configuration",exact:true}).click();
  expect((await runtimeWrite).status()).toBe(200);
  await expect(page.getByRole("dialog",{name:"Voice pipeline",exact:true})).toHaveCount(0);
  expect(await (await page.request.get(`${server.origin}/api/local-agents/vauxr-support/runtime`)).json()).toMatchObject({profile_id:"pipeline-local"});
  await server.restart(); await page.reload();
  await openAgentAction(page, "Voice pipeline for Vauxr Support");
  await page.getByRole("button", {name:"Edit Vauxr Support",exact:true}).click();
  await expect(entity.getByRole("radio", {name:/Pipeline local model/})).toBeChecked();
});
