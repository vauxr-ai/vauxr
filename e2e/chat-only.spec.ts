import { talkWithAgent } from "./auth-fixture";
import {openAgentAction} from "./auth-fixture";
import {savePipelineAndReopen} from "./pipeline-controls";
import { pipelineEnabled, expectPipelineEnabled, pipelineMode } from "./pipeline-controls";
import { closeAgentDetail } from "./auth-fixture";
import { openIntegrations } from "./auth-fixture";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { test, expect, login, requestIntegration, client, socket } from "./auth-fixture";

const artifacts = process.env.VAUXR_ASSISTANT_ARTIFACT_DIR;
for (const width of [375, 390, 1366]) for (const theme of ["light", "dark"]) {
  test(`chat-only persists and browser sends real text without voice ${width} ${theme}`, async ({ page, server }) => {
    test.setTimeout(60000);
    await page.setViewportSize({ width, height: 844 });
    await page.addInitScript(() => {
      (window as any).micCalls = 0;
      navigator.mediaDevices.getUserMedia = async () => {
        (window as any).micCalls++;
        throw new Error("Chat-only must never request a microphone");
      };
    });
    const operations: string[] = [];
    page.on("websocket", ws => ws.on("framesent", frame => {
      if (typeof frame.payload === "string") operations.push(JSON.parse(frame.payload).type);
    }));
    await login(page, server);
    await page.getByLabel("Appearance").selectOption(theme);
    const { request, secret } = await requestIntegration(server, "Household text assistant");
    const enrollment = page.getByRole("region", { name: "Integration enrollment", exact: true });
    await openIntegrations(page);
    await enrollment.getByRole("button", { name: "Refresh integration requests", exact: true }).click();
    const row = enrollment.getByRole("region", { name: `Integration request ${request.request_id}`, exact: true });
    await row.getByLabel("Integration matching code").fill(request.user_code);
    await row.getByRole("checkbox").check();
    await row.getByText("Approve matching integration").click();
    const delivery = await client(server, "deliver", secret);
    await client(server, "ack", { ...secret, credential: delivery.credential, saved: true });
    const agent = await socket(server, "/agent", { type: "agent.auth", token: delivery.credential });
    try {
      await closeAgentDetail(page);
      await page.getByRole("button", {name:"Agents",exact:true}).click();
      await page.getByRole("button", {name: "Refresh agents", exact: true}).click();
      await openAgentAction(page, "Voice pipeline for Household text assistant");
      const voice = page.getByRole("region", { name: "Agent voice", exact: true });
      await pipelineEnabled(voice, "Pipeline", false);
      await pipelineEnabled(voice, "Live", false);
      for (const mode of ["Pipeline", "Live"]) { await pipelineMode(voice, mode); await expect(voice.getByRole("button", {name:`Default ${mode}`, exact:true})).toHaveAttribute("aria-pressed", "false"); }
      await savePipelineAndReopen(voice);
      await expect(voice.getByText(/Chat-only · No voice modes enabled/)).toBeVisible();
      await closeAgentDetail(page);
      await page.getByRole("switch", { name: "Power", checked: false }).click();
      const assistant = page.locator("#voice-assistant");
      await expect(page.getByRole("switch", {name: "Power", checked: true})).toBeVisible();
      await closeAgentDetail(page);
      await talkWithAgent(page, `int_${request.request_id}`);
      await assistant.getByText("Chat", { exact: true }).click();
      await expect(assistant.getByLabel("Message", { exact: true })).toBeEnabled();
      await expect(assistant.getByRole("button", { name: /Hold to Talk|Action:/i })).toHaveCount(0);
      await expect(assistant.getByRole("slider", { name: "Output volume" })).toHaveCount(0);
      await expect(assistant.getByText("Chat-only · Voice unavailable. Use text below.", { exact: true })).toBeVisible();
      await closeAgentDetail(page);
      await assistant.getByLabel("Message").fill("Explain the selected display name");
      await closeAgentDetail(page);
      await assistant.getByRole("button", { name: "Send text", exact: true }).click();
      await expect.poll(() => agent.messages.some(frame => frame.type === "agent.transcript")).toBe(true);
      const frame = agent.messages.find(frame => frame.type === "agent.transcript")!;
      expect(frame.text).toBe("Explain the selected display name");
      expect(frame).not.toHaveProperty("uiContext");
      expect(frame.text).not.toContain(delivery.credential);
      agent.ws.send(JSON.stringify({ type: "agent.response.delta", deviceId: frame.deviceId, runId: "text-run", text: "The display name identifies this agent. This is a text-only response." }));
      agent.ws.send(JSON.stringify({ type: "agent.response.end", deviceId: frame.deviceId, runId: "text-run" }));
      await expect(assistant.getByLabel("Agent text response")).toContainText("text-only response");
      expect(await page.evaluate(() => (window as any).micCalls)).toBe(0);
      expect(operations.filter(type => ["voice.start", "voice.end", "realtime.start"].includes(type))).toEqual([]);
      if (artifacts) {
        mkdirSync(artifacts, { recursive: true });
        await closeAgentDetail(page);
        await assistant.getByLabel("Agent text response").scrollIntoViewIfNeeded();
        await page.screenshot({ path: resolve(artifacts, `chat-only-${width}-${theme}-text-response.png`) });
      }
      await page.keyboard.press("Escape");
      await server.restart();
      await page.reload();
      await openAgentAction(page, "Voice pipeline for Household text assistant");
      await expectPipelineEnabled(voice, "Pipeline", false);
      await expectPipelineEnabled(voice, "Live", false);
      await closeAgentDetail(page);
      await page.getByRole("switch", { name: "Power", checked: false }).click();
      await expect(assistant.locator(".assistant-route h2")).toHaveText('Household text assistant');
      await expect(assistant.getByText("Chat-only · Voice unavailable. Use text below.", { exact: true })).toBeVisible();
      expect(await page.evaluate(() => (window as any).micCalls)).toBe(0);
      expect(operations.filter(type => ["voice.start", "voice.end", "realtime.start"].includes(type))).toEqual([]);
    } finally { agent.ws.close(); }
  });
}
