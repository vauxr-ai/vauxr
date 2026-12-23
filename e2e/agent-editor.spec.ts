import {openAgentAction} from "./auth-fixture";
import { pipelineEnabled, expectPipelineEnabled } from "./pipeline-controls";
import { createServer, type Socket } from 'node:net';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { test, expect, login, seedRealtimeAgent } from './auth-fixture';

const agentId = 'f'.repeat(32);
const originalName = 'Synthetic realtime integration';
const renamed = 'Household acceptance agent';
const artifactDir = '/tmp/vauxr-agents-editor-screenshots';
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAALUlEQVR4nGOsc7vDQEvARFPTRy0YtWDUglELRi0YtWDUglELRi0YtWDUAioCAEG9AeBdi826AAAAAElFTkSuQmCC', 'base64');

// A TCP Wyoming peer, not a replacement for the production HTTP/synthesis handlers.
async function wyoming() {
  const calls: any[] = [];
  const peers = new Set<Socket>();
  const pcm = Buffer.alloc(24000);
  for (let n = 0; n < pcm.length / 2; n++) pcm.writeInt16LE(Math.round(2000 * Math.sin(n * 2 * Math.PI * 440 / 24000)), n * 2);
  const server = createServer(socket => {
    peers.add(socket); socket.on('close', () => peers.delete(socket)); socket.on('error', () => {});
    let buffer = Buffer.alloc(0);
    const send = (type: string, data = {}, payload?: Buffer) => socket.write(Buffer.concat([
      Buffer.from(JSON.stringify({ type, data_length: Buffer.byteLength(JSON.stringify(data)), ...(payload ? { payload_length: payload.length } : {}) }) + '\n'), Buffer.from(JSON.stringify(data)), payload || Buffer.alloc(0),
    ]));
    socket.on('data', chunk => {
      buffer = Buffer.concat([buffer, chunk]);
      while (buffer.includes(10)) {
        const end = buffer.indexOf(10), event = JSON.parse(buffer.subarray(0, end).toString());
        buffer = buffer.subarray(end + 1);
        if (event.type === 'describe') send('info', { tts: [{ name: 'Acceptance Piper', voices: [{name: 'fixture_a'}, {name: 'fixture_b'}] }], asr: [{name:'Acceptance Whisper'}] });
        else if (event.type === 'synthesize') {
          calls.push(event.data);
          send('audio-start', {rate:24000, width:2, channels:1});
          send('audio-chunk', {rate:24000, width:2, channels:1}, pcm.subarray(0, 12000));
          send('audio-chunk', {rate:24000, width:2, channels:1}, pcm.subarray(12000));
          send('audio-stop');
        } else socket.destroy(new Error('Unexpected Wyoming operation'));
      }
    });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  return { port: (server.address() as any).port as number, calls, pcm,
    close: async () => { for (const peer of peers) peer.destroy(); await new Promise<void>(resolve => server.close(() => resolve())); } };
}

for (const width of [390, 1366]) for (const theme of ['light', 'dark']) {
  test(`agent editor persists identity and keyboard pipeline; real browser WAV ${width} ${theme}`, async ({page, server}) => {
    test.setTimeout(90000);
    page.setDefaultTimeout(15000);
    const peer = await wyoming();
    try {
      seedRealtimeAgent(server);
      writeFileSync(resolve(server.data, 'speech.json'), JSON.stringify({version:1,
        providers: [
          {id:'fixture_stt',kind:'stt',adapter:'wyoming',model:'fixture',host:'127.0.0.1',port:peer.port},
          {id:'fixture_tts',kind:'tts',adapter:'wyoming',model:'fixture',host:'127.0.0.1',port:peer.port,voices:['fixture_a','fixture_b']},
          {id:'fixture_live',kind:'realtime',adapter:'openai-live',model:'gpt-realtime',host:'api.openai.com',port:443,voices:['ash']},
        ], defaults:{mode:'standard',stt_backend:'fixture_stt',tts_backend:'fixture_tts',voices:{fixture_tts:'fixture_a'},realtime_backend:'fixture_live',realtime_voice:'ash'},devices:{}}));
      await server.restart();
      await page.addInitScript(() => {
        (window as any).decodedSamples = [];
        const original = HTMLMediaElement.prototype.play;
        HTMLMediaElement.prototype.play = function () {
          this.addEventListener('loadedmetadata', () => (window as any).decodedSamples.push({src:this.currentSrc,duration:this.duration}), {once:true});
          return original.call(this);
        };
      });
      await page.setViewportSize({width,height:844});
      let avatarGets = 0;
      page.on("request", request => {
        if (request.method() === "GET" && request.url().endsWith(`/api/agents/${agentId}/avatar`)) avatarGets++;
      });
      await login(page, server);
      await page.getByLabel('Appearance').selectOption(theme);
      await page.getByRole('button',{name:'Agents',exact:true}).click();
      await expect(page.getByRole('heading',{name:'Agents available for use on voice devices',exact:true})).toBeVisible();
      const row = page.locator(`main li[data-agent-id="${agentId}"]`);
      await row.click({position:{x:5,y:5}});
      await expect(page.locator('dialog')).toHaveCount(0);
      await row.getByRole('button',{name:'Edit agent name'}).click();
      await row.getByLabel('Agent name',{exact:true}).fill('Cancelled name');
      await row.getByRole('button',{name:'Cancel name edit'}).click();
      await expect(page.getByRole('heading',{name:originalName, level:3, exact:true})).toBeVisible();
      await row.getByRole('button',{name:'Edit agent name'}).click();
      await row.getByLabel('Agent name',{exact:true}).fill(renamed);
      await row.getByRole('button',{name:'Save name',exact:true}).click();
      const savedRow = page.locator(`main li[data-agent-id="${agentId}"]`);
      await expect(savedRow).toBeVisible();
      const modal = page.locator('dialog.agent-detail-modal');
      const upload = page.waitForResponse(r => r.url().endsWith(`/api/agents/${agentId}/avatar`) && r.request().method()==='POST');
      const pencil = savedRow.getByRole('button',{name:'Edit agent name'});
      const heading = savedRow.getByRole('heading',{name:renamed,exact:true});
      const titleBox = (await heading.boundingBox())!, pencilBox = (await pencil.boundingBox())!;
      expect(pencilBox.x - titleBox.x - titleBox.width).toBeLessThan(20);
      await expect(modal.getByText(/Agent ID:|This route is shared|Integration configuration/)).toHaveCount(0);
      const avatarButton = savedRow.getByRole('button',{name:`Edit avatar for ${renamed}`});
      await avatarButton.click();
      const avatarDialog = page.getByRole('dialog',{name:'Edit agent avatar',exact:true});
      await page.keyboard.press('Escape');
      await expect(avatarButton).toBeFocused();
      await avatarButton.press('Enter');
      for (let n = 0; n < 6; n++) {
        await page.keyboard.press('Tab');
        expect(await avatarDialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
      }
      mkdirSync(artifactDir,{recursive:true});
      await page.screenshot({path:resolve(artifactDir,`agent-avatar-${width}-${theme}.png`)});
      await avatarDialog.getByLabel('Choose agent avatar').setInputFiles({name:'bad.txt',mimeType:'text/plain',buffer:Buffer.from('invalid')});
      await expect(avatarDialog.getByRole('alert')).toContainText('Choose a PNG');
      expect(avatarGets).toBe(0);
      await avatarDialog.getByLabel('Choose agent avatar').setInputFiles({name:'safe-fixture.png',mimeType:'image/png',buffer:png});
      await expect(avatarDialog).toHaveCount(0);
      await expect(avatarButton).toBeFocused();
      expect((await upload).status()).toBe(200);
      await expect.poll(() => savedRow.locator('.agent-avatar img').evaluateAll(images => images.every(image => (image as HTMLImageElement).naturalWidth > 0) && images.length > 0)).toBe(true);
      mkdirSync(artifactDir,{recursive:true});
      expect(avatarGets).toBe(1);
      await page.screenshot({path:resolve(artifactDir,`agent-identity-${width}-${theme}.png`)});
      await expect(page.locator('dialog')).toHaveCount(0);
      await openAgentAction(page, `Voice pipeline for ${renamed}`);
      await expect(modal).toHaveAccessibleName('Voice pipeline');
      const voice = modal.getByRole('region',{name:'Agent voice',exact:true});
      await expect(modal.getByRole('heading',{name:'Voice pipeline',exact:true})).toBeVisible();
      await voice.getByRole('button',{name:'Edit Text To Speech',exact:true}).click();
      await expect(page.getByRole('button',{name:'Test selected voice'})).toBeDisabled();
      await page.keyboard.press('Escape');
      mkdirSync(artifactDir,{recursive:true});
      await voice.getByRole('tab',{name:'Pipeline',exact:true}).scrollIntoViewIfNeeded();
      await page.screenshot({path:resolve(artifactDir,`agent-pipeline-${width}-${theme}-pipeline.png`)});
      await voice.locator('.agent-pipeline').screenshot({path:resolve(artifactDir,`agent-graph-${width}-${theme}-pipeline.png`)});
      await expect(voice.locator('.pipeline-device .pipeline-entity')).toHaveCount(1);
      await expect(voice.locator('.pipeline-agent .pipeline-entity')).toHaveCount(1);
      await expect(voice.locator('.pipeline-provider')).toHaveCount(2);
      await voice.getByRole('button',{name:`Edit ${renamed}`,exact:true}).click();
      const agentPopover = page.getByRole('dialog',{name:`${renamed} settings`,exact:true});
      await expect(agentPopover).toContainText('managed by its enrolled integration');
      await page.keyboard.press('Escape');
      await expect(voice).toBeVisible();
      await expect(voice.getByRole('button',{name:`Edit ${renamed}`,exact:true})).toBeFocused();
      for (let n = 0; n < 6; n++) {
        await page.keyboard.press('Tab');
        expect(await modal.evaluate(el => el.contains(document.activeElement))).toBe(true);
      }
      const deviceDetails = voice.locator('.pipeline-device-info summary').first();
      await deviceDetails.focus(); await page.keyboard.press('Space');
      await expect(voice.locator('.pipeline-device-info').first()).toHaveAttribute('open','');
      await page.keyboard.press('Space');
      await voice.getByRole('button',{name:'Edit Speech To Text',exact:true}).click();
      const sttPopover = page.getByRole('dialog',{name:'Speech To Text settings',exact:true});
      await expect(sttPopover.getByRole('radio').first()).toBeFocused();
      await page.screenshot({path:resolve(artifactDir,`agent-popover-${width}-${theme}-stt.png`)});
      await page.keyboard.press('Escape');
      await expect(voice.getByRole('button',{name:'Edit Speech To Text',exact:true})).toBeFocused();
      const pipeline = voice.getByRole('tab',{name:'Pipeline',exact:true});
      await pipeline.focus(); await page.keyboard.press('ArrowRight');
      await expect(voice.getByRole('tab',{name:'Live',exact:true})).toBeFocused();
      await page.screenshot({path:resolve(artifactDir,`agent-pipeline-${width}-${theme}-live.png`)});
      await voice.locator('.agent-pipeline').screenshot({path:resolve(artifactDir,`agent-graph-${width}-${theme}-live.png`)});
      await page.keyboard.press('ArrowLeft'); await expect(pipeline).toBeFocused();
      await pipelineEnabled(voice, 'Live', false);
      await pipelineEnabled(voice, 'Pipeline', true);
      await voice.getByRole('button',{name:'Default Pipeline',exact:true}).click();
      await voice.getByRole('button',{name:'Save pipeline configuration'}).click();
      await expect(modal).toHaveCount(0);
      await expect(page.getByLabel(`Actions for ${renamed}`,{exact:true})).toBeFocused();
      await page.reload();
      await expect.poll(() => savedRow.locator('.agent-avatar img').evaluateAll(images => images.length>0 && images.every(i=>(i as HTMLImageElement).naturalWidth>0))).toBe(true);
      const avatar = await page.request.get(`${server.origin}/api/agents/${agentId}/avatar`);
      expect(avatar.status()).toBe(200); expect(avatar.headers()['content-type']).toContain('image/png'); expect((await avatar.body()).subarray(1,4).toString()).toBe('PNG');
      await expect(modal).toHaveCount(0);
      await openAgentAction(page, `Voice pipeline for ${renamed}`);
      await expectPipelineEnabled(voice, 'Live', false);
      await page.keyboard.press('Escape');
      await page.getByRole("switch", { name: "Power", checked: false }).click({timeout:5000});
      await expect(page.getByRole("switch", { name: "Power", checked: true })).toBeVisible();
      await page.getByRole('button',{name:'Collapse Voice Assistant',exact:true}).click();
      await openAgentAction(page, `Voice pipeline for ${renamed}`);
      await voice.getByRole('button',{name:'Edit Text To Speech',exact:true}).click();
      const ttsPopover = page.getByRole('dialog',{name:'Text To Speech settings',exact:true});
      await ttsPopover.getByRole('radio',{name:'fixture_a',exact:true}).focus();
      await page.keyboard.press('ArrowDown');
      await expect(ttsPopover.getByRole('radio',{name:'fixture_b',exact:true})).toBeChecked();
      await expect(ttsPopover.getByRole('radio',{name:'fixture_b',exact:true})).toBeFocused();
      for (let n=0;n<9;n++) { await page.keyboard.press('Tab'); expect(await ttsPopover.evaluate(el=>el.contains(document.activeElement))).toBe(true); }
      const popoverBounds = await ttsPopover.boundingBox();
      expect(popoverBounds!.x).toBeGreaterThanOrEqual(0); expect(popoverBounds!.x+popoverBounds!.width).toBeLessThanOrEqual(width);
      await page.keyboard.press('Escape');
      await expect(voice.getByRole('button',{name:'Edit Text To Speech',exact:true})).toBeFocused();
      const ttsLabel = voice.locator('.pipeline-output strong');
      const labelBefore = await ttsLabel.boundingBox();
      for (const label of await voice.locator('.pipeline-entity-label').all()) {
        expect(await label.evaluate(el=>getComputedStyle(el).borderTopWidth)).toBe('0px');
      }
      const before = readFileSync(resolve(server.data,'speech.json'),'utf8');
      const preview = page.waitForResponse(r => r.url().endsWith('/api/speech/preview') && r.request().method()==='POST');
      await page.getByRole('button',{name:'Test selected voice'}).click();
      const response = await preview;
      expect(response.status()).toBe(200); expect(response.headers()['content-type']).toContain('audio/wav');
      const wav = await response.body();
      expect(wav.subarray(0,4).toString()).toBe('RIFF'); expect(wav.subarray(8,12).toString()).toBe('WAVE');
      const offset = wav.indexOf(Buffer.from('data')); expect(offset).toBeGreaterThan(0);
      expect(wav.subarray(offset+8)).toEqual(peer.pcm);
      expect(Math.abs((await ttsLabel.boundingBox())!.y - labelBefore!.y)).toBeLessThan(1);
      expect(peer.calls).toEqual([{text:'Hello! This is a preview of my voice.',voice:{name:'fixture_b'}}]);
      await expect.poll(() => page.evaluate(() => (window as any).decodedSamples.filter((s:any) => s.src.startsWith('blob:') && s.duration>0).length)).toBeGreaterThan(0);
      expect(readFileSync(resolve(server.data,'speech.json'),'utf8')).toBe(before);
      const bounds = await modal.evaluate(el => { const rect=el.getBoundingClientRect(); return {left:rect.left,right:rect.right,fields:[...el.querySelectorAll('select,input:not([type=file])')].map(f=>{const b=f.getBoundingClientRect();return {left:b.left,right:b.right};})}; });
      expect(bounds.left).toBeGreaterThanOrEqual(0); expect(bounds.right).toBeLessThanOrEqual(width);
      for (const field of bounds.fields) { expect(field.left).toBeGreaterThanOrEqual(bounds.left); expect(field.right).toBeLessThanOrEqual(bounds.right); }
      await page.getByRole('button',{name:'Stop voice sample'}).scrollIntoViewIfNeeded();
      mkdirSync(artifactDir,{recursive:true});
      await page.screenshot({path:resolve(artifactDir,`agent-editor-${width}-${theme}.png`)});
      await expect(voice).toBeVisible();
      await page.keyboard.press('Escape');
      const diagnosticsTrigger = page.getByLabel(`Actions for ${renamed}`,{exact:true});
      await openAgentAction(page, `Runtime settings for ${renamed}`);
      const diagnostics = page.getByRole('dialog',{name:'Agent runtime settings',exact:true});
      for (let n = 0; n < 6; n++) {
        await page.keyboard.press('Tab');
        expect(await diagnostics.evaluate(el => el.contains(document.activeElement))).toBe(true);
      }
      await diagnostics.getByRole('tab',{name:'Diagnostics',exact:true}).click();
      await expect(diagnostics.getByText(`Agent ID: ${agentId}`,{exact:true})).toBeVisible();
      await page.screenshot({path:resolve(artifactDir,`agent-diagnostics-${width}-${theme}.png`)});
      await page.keyboard.press('Escape'); await expect(diagnosticsTrigger).toBeFocused();
      await page.getByRole('button',{name:'Devices',exact:true}).click();
      const card = page.locator('main li').first();
      await card.getByRole('button').first().click();
      await card.getByRole('button',{name:'Override agent voice pipeline defaults'}).click();
      const devicePipeline = page.getByRole('dialog', {name:'Voice pipeline', exact:true});
      const graph = devicePipeline.getByRole('group',{name:'Pipeline voice pipeline',exact:true});
      const sample = graph.getByRole('button',{name:'Test selected voice'});
      await expect(sample).toBeEnabled();
      const persisted = readFileSync(resolve(server.data,'speech.json'),'utf8');
      const devicePreview = page.waitForResponse(r=>r.url().endsWith('/api/speech/preview') && r.request().method()==='POST');
      await sample.focus(); await page.keyboard.press('Enter');
      const deviceResponse = await devicePreview;
      expect(deviceResponse.status()).toBe(200);
      expect(deviceResponse.request().postDataJSON().voice).toBe('fixture_a');
      const deviceWav = await deviceResponse.body();
      expect(deviceWav.subarray(0,4).toString()).toBe('RIFF');
      expect(deviceWav.subarray(deviceWav.indexOf(Buffer.from('data'))+8)).toEqual(peer.pcm);
      await expect.poll(()=>page.evaluate(()=>(window as any).decodedSamples.filter((s:any)=>s.src.startsWith('blob:') && s.duration>0).length)).toBeGreaterThan(1);
      expect(readFileSync(resolve(server.data,'speech.json'),'utf8')).toBe(persisted);
      await graph.screenshot({path:resolve(artifactDir,`device-tts-${width}-${theme}.png`)});
      await devicePipeline.getByRole("button", {name:"Close dialog"}).click();
      await page.getByRole("switch", { name: "Power", checked: true }).click();
      await card.getByRole("button", {name:"Override agent voice pipeline defaults"}).click();
      await expect(sample).toBeDisabled();
      const tooltipTrigger = graph.locator('.pipeline-sample-trigger');
      await tooltipTrigger.focus();
      await expect(graph.getByRole('tooltip')).toHaveText('Connect browser voice to test a sample.');
      await expect(graph.getByRole('tooltip')).toBeVisible();

    } finally { await peer.close(); }
  });
}
