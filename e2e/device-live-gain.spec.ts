import { expect, login, seedRealtimeAgent, test } from "./auth-fixture";

for (const width of [375, 1366]) {
  test(`device Live gain saves zero and restores inheritance at ${width}px`, async ({ page, server }) => {
    await page.setViewportSize({ width, height: 900 });
    seedRealtimeAgent(server);
    await server.restart();
    await login(page, server);
    async function connectBrowser() {
      await page.getByRole("button", { name: "Connect browser", exact: true }).click();
      await expect(page.locator("#voice-companion").getByLabel("Conversation agent")).toBeEnabled();
      await page.getByRole("button", { name: "Collapse voice companion" }).click();
    }
    await connectBrowser();

    async function openPipeline() {
      await page.getByRole("button", { name: "Devices", exact: true }).click();
      await page.locator("main li").first().getByRole("button").first().click({ timeout: 8000 });
      const pipeline = page.getByRole("region", { name: "Assigned agent", exact: true });
      await pipeline.getByRole("button", { name: "Override agent voice pipeline defaults" }).click();
      return pipeline;
    }

    let pipeline = await openPipeline();
    const gainInput = () => pipeline.getByRole("spinbutton", { name: "Live output gain (dB)" });
    const save = () => pipeline.getByRole("button", { name: "Save gain override" });
    const inherit = () => pipeline.getByRole("button", { name: "Inherit server gain (6 dB)" });
    await expect(gainInput()).toHaveCount(0);
    await pipeline.getByLabel("Voice mode", { exact: true }).selectOption("realtime");
    await expect(gainInput()).toHaveValue("6");
    await expect(inherit()).toBeDisabled();
    const inputBox = (await gainInput().boundingBox())!;
    const panelBox = (await pipeline.boundingBox())!;
    expect(inputBox.x).toBeGreaterThanOrEqual(panelBox.x);
    expect(inputBox.x + inputBox.width).toBeLessThanOrEqual(panelBox.x + panelBox.width);

    await gainInput().fill("12.01");
    await expect(save()).toBeDisabled();
    await gainInput().fill("0");
    await save().click();
    await expect(gainInput()).toHaveAccessibleDescription(/Device override: 0 dB/);

    await page.reload();
    await connectBrowser();
    pipeline = await openPipeline();
    await expect(gainInput()).toHaveValue("0");
    await inherit().click();
    await expect(gainInput()).toHaveAccessibleDescription(/Inheriting server default: 6 dB/);
    await expect(gainInput()).toHaveValue("6");
  });
}
