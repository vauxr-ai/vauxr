import {mkdirSync,readFileSync} from 'node:fs';
import {test, expect, login, seedRealtimeAgent, openAgentAction} from './auth-fixture';

for (const width of [390,1366]) {
  test(`default status is pill-only in list and runtime settings ${width}`, async ({page,server},testInfo) => {
    await page.setViewportSize({width,height:width===390?844:768});
    await seedRealtimeAgent(server);
    await login(page,server);
    await page.getByLabel('Appearance').selectOption(width===390?'dark':'light');
    const row=(name:string)=>page.locator('.agent-list > li').filter({has:page.getByRole('heading',{name,exact:true,level:3})});
    const runtime=page.getByRole('dialog',{name:'Agent runtime settings',exact:true});
    const assertDefault=async(surface:ReturnType<typeof row>)=>{
      await expect(surface.locator('.pill').getByText('Default',{exact:true})).toHaveCount(1);
      await expect(surface.getByRole('button',{name:/^(Default|Set as default)$/})).toHaveCount(0);
    };
    await assertDefault(row('Synthetic realtime integration'));
    await openAgentAction(page,'Runtime settings for Synthetic realtime integration');
    await assertDefault(runtime);
    await runtime.getByRole('tab',{name:'Diagnostics',exact:true}).click();
    await expect(runtime.getByText('Default',{exact:true})).toHaveCount(1);
    await page.keyboard.press('Escape');
    await openAgentAction(page,'Runtime settings for Vauxr Support');
    await expect(runtime.getByText('Not default',{exact:true})).toHaveCount(0);
    const action=runtime.getByRole('button',{name:'Set as default',exact:true});
    await expect(action).toBeEnabled();
    await runtime.getByRole('tab',{name:'Configuration',exact:true}).click();
    // The inactive local-runtime form is taller than Diagnostics; keep its save action visible.
    await runtime.getByLabel(/^(Support|Model) provider$/).selectOption('ollama');
    const save=runtime.getByRole('button',{name:'Save agent runtime',exact:true});
    await expect(save).toBeVisible();
    expect(await save.evaluate(el=>{
      const r=el.getBoundingClientRect(), dialog=el.closest('dialog')!.getBoundingClientRect();
      return r.bottom<=dialog.bottom && r.top>=dialog.top;
    })).toBe(true);
    const originalRouting=JSON.parse(readFileSync(server.data+'/agents.json','utf8')).active_agent;
    let activationRequests=0, nativeDialogs=0;
    page.on('request',request=>{if(request.method()==='POST' && request.url().endsWith('/activate')) activationRequests++;});
    page.on('dialog',async dialog=>{nativeDialogs++;await dialog.dismiss();});
    const confirmation=page.getByRole('dialog',{name:'Set default agent',exact:true});
    await action.click();
    await expect(confirmation).toContainText('This changes server routing, not just your Voice Assistant.');
    await confirmation.getByRole('button',{name:'Cancel',exact:true}).click();
    await expect(confirmation).toHaveCount(0);
    expect(activationRequests).toBe(0);
    expect(JSON.parse(readFileSync(server.data+'/agents.json','utf8')).active_agent).toBe(originalRouting);
    await expect(action).toBeFocused();
    await action.click();await page.keyboard.press('Escape');
    await expect(confirmation).toHaveCount(0);expect(activationRequests).toBe(0);
    await action.click();
    await confirmation.getByRole('button',{name:'Set as default',exact:true}).click();
    await expect(confirmation).toHaveCount(0);
    expect(activationRequests).toBe(1);expect(nativeDialogs).toBe(0);
    await assertDefault(runtime);
    const artifacts=testInfo.outputPath('screenshots');
    mkdirSync(artifacts,{recursive:true});
    await page.screenshot({path:`${artifacts}/runtime-default-${width}.png`});
    // Check the affected modal's bounds without rerunning the exhaustive design matrix.
    expect(await runtime.evaluate(el=>{
      const r=el.getBoundingClientRect();
      return r.x>=0 && r.y>=0 && r.right<=innerWidth && r.bottom<=innerHeight && el.scrollWidth<=el.clientWidth;
    })).toBe(true);
    await page.keyboard.press('Escape');
    await assertDefault(row('Vauxr Support'));
    await expect(row('Synthetic realtime integration').getByRole('button',{name:'Set as default',exact:true})).toBeEnabled();
    await row('Synthetic realtime integration').getByRole('button',{name:'Set as default',exact:true}).click();
    await confirmation.getByRole('button',{name:'Cancel',exact:true}).click();
    await assertDefault(row('Vauxr Support'));
    expect(activationRequests).toBe(1);expect(nativeDialogs).toBe(0);
    await page.reload();
    await assertDefault(row('Vauxr Support'));
    await openAgentAction(page,'Runtime settings for Vauxr Support');
    await assertDefault(runtime);
    await runtime.getByRole('tab',{name:'Diagnostics',exact:true}).click();
    await expect(runtime.getByText('Default',{exact:true})).toHaveCount(1);
  });
}
