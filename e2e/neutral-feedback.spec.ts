import {test, expect, login} from './auth-fixture';

for (const theme of ['light', 'dark']) {
  test(`neutral controls retain geometry and tactile feedback in ${theme}`, async ({page, server}, testInfo) => {
    await login(page, server);
    await page.getByLabel('Appearance').selectOption(theme);
    const button = page.getByRole('button', {name:'Refresh agents', exact:true});
    await page.mouse.move(0,0);
    const box = await button.boundingBox();
    await button.hover();
      await page.waitForTimeout(250);
    expect(await button.evaluate(el => { const probe = document.createElement('span'); probe.style.color = 'var(--accent)'; el.append(probe); const accent = getComputedStyle(probe).color; probe.remove(); return getComputedStyle(el).borderColor === accent; })).toBe(true);
    expect(await button.boundingBox()).toEqual(box);
    await page.screenshot({path: testInfo.outputPath(`neutral-${theme}.png`)});
    await page.mouse.down();
    expect(await button.evaluate(el => getComputedStyle(el).boxShadow)).toContain('inset');
    expect(await button.boundingBox()).toEqual(box);
    await page.mouse.move(0,0); await page.mouse.up();
    await page.keyboard.press("Tab"); await button.focus();
    expect(await button.evaluate(el => el.matches(':focus-visible'))).toBe(true);
    await button.evaluate((el: HTMLButtonElement) => { el.disabled = true; });
    await button.hover({force:true});
    await expect(button).toHaveCSS('box-shadow', 'none');
  });
}

for (const theme of ['light', 'dark']) {
  test(`representative secondary surfaces and accent exclusions ${theme}`, async ({page, server}) => {
    await login(page, server);
    await page.getByLabel('Appearance').selectOption(theme);
    const check = async (button: import('@playwright/test').Locator) => {
      await page.mouse.move(0, 0);
      const box = await button.boundingBox();
      await button.hover();
      await page.waitForTimeout(250);
      expect(await button.evaluate(el => { const p=document.createElement('i'); p.style.color='var(--accent)'; el.append(p); const c=getComputedStyle(p).color; p.remove(); return getComputedStyle(el).borderColor===c; })).toBe(true);
      expect(await button.boundingBox()).toEqual(box);
      await page.mouse.down();
      expect(await button.evaluate(el => getComputedStyle(el).boxShadow)).toContain('inset');
      expect(await button.boundingBox()).toEqual(box);
      await page.mouse.move(0,0); await page.mouse.up();
    };
    const primary=page.getByRole('button',{name:'+ Add Agent',exact:true});
    const gradient=await primary.evaluate(el=>getComputedStyle(el).backgroundImage);
    await primary.hover();
    expect(await primary.evaluate(el=>getComputedStyle(el).backgroundImage)).toContain('gradient');
    expect(gradient).toContain('gradient');
    const companion=page.locator('#voice-companion');
    // Power enables the otherwise disabled audio toggles.
    await companion.getByRole('switch',{name:'Power'}).click();
    await page.waitForTimeout(700);
    for (const button of await companion.locator('.emulator-audio-toggle').all()) await check(button);
    const summary=page.getByLabel('Actions for Vauxr Support',{exact:true});
    await summary.click();
    await check(page.getByRole('button',{name:'Voice pipeline for Vauxr Support',exact:true}));
    await summary.click();
    await primary.click();
    await check(page.getByRole('dialog').locator('button.icon-close'));
    await page.getByRole('dialog').locator('button.icon-close').click();
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await check(page.getByRole('button',{name:'+ Add voice provider',exact:true}));
  });
}
