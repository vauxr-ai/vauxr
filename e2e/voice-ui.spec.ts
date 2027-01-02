import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import type { Page } from "@playwright/test";
// Synthetic oscillator input; real Chromium AudioContext, worklet and PCM conversion.
// Local WS response stub avoids any speech inference or paid provider.
import { test, expect, login, seedRealtimeAgent, openAgentAction } from "./auth-fixture";

// Optional authenticated state captures; automatic auth snapshots remain disabled.
async function capture(page: Page, state: string) {
  const directory = process.env.VAUXR_B2_ARTIFACT_DIR;
  if (!directory) return;
  mkdirSync(directory, { recursive: true });
  await page.screenshot({ path: resolve(directory, `voice-${state}.png`) });
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    const state = { gain: null as GainNode | null, tracks: [] as MediaStreamTrack[], contexts: [] as AudioContext[], all: [] as AudioContext[] };
    const Original = window.AudioContext;
    window.AudioContext = class extends Original {
      constructor(options?: AudioContextOptions) { super(options); state.all.push(this); }
    };
    (window as any).voiceTest = state;
    navigator.mediaDevices.getUserMedia = async () => {
      const ctx = new AudioContext({ sampleRate: 16000 });
      state.contexts.push(ctx);
      const oscillator = ctx.createOscillator(); oscillator.frequency.value = 220;
      const gain = ctx.createGain(); gain.gain.value = 0; state.gain = gain;
      const destination = ctx.createMediaStreamDestination();
      oscillator.connect(gain).connect(destination); oscillator.start(); await ctx.resume();
      state.tracks.push(...destination.stream.getTracks());
      return destination.stream;
    };
  });
});

for (const width of [390, 1280]) {
  test(`Voice Assistant keeps push geometry across voice states at ${width}px`, async ({ page, server }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "userAgentData", {
        configurable: true, value: { brands: [{ brand: "Google Chrome" }] },
      });
      class LocalSpeech extends EventTarget {
        static async available() { return "available"; }
        processLocally = false;
        start() {
          (window as any).wakeRecognitionStarted = true;
          this.dispatchEvent(new Event("start"));
        }
        abort() {}
      }
      Object.defineProperty(window, "SpeechRecognition", { configurable: true, value: LocalSpeech });
    });
    let speak!: () => void;
    let voiceStarted = false;
    await page.routeWebSocket(/\/device$/, ws => {
      ws.onMessage(message => {
        if (typeof message !== "string") return;
        const { type } = JSON.parse(message);
        if (type === "hello") ws.send(JSON.stringify({ type: "hello" }));
        if (type === "voice.start") { voiceStarted = true; ws.send(JSON.stringify({ type: "ready" })); }
      });
      speak = () => {
        ws.send(JSON.stringify({ type: "audio.start", sample_rate: 16000 }));
        const playback = Buffer.alloc(32003); playback[0] = 2;
        ws.send(playback);
      };
    });
    await login(page, server);
    const expand = page.getByRole("button", { name: "Expand Voice Assistant" });
    if (await expand.isVisible()) await expand.click();
    const panel = page.getByRole("complementary", { name: "Talk panel" });
    const push = panel.locator("button.emulator-action", { hasText: /^push$/ });
    const status = panel.locator(".emulator-state");
    await expect(page.locator(".assistant-header [role=status]")).toHaveCount(0);
    const mute = panel.getByRole("button", { name: /^(Mute|Unmute) microphone$/ });
    const sfx = panel.getByRole("button", { name: "Disable sound effects" });
    await expect(sfx).toHaveAttribute("aria-pressed", "true");
    const log = page.getByRole("button", { name: "Show log" });
    const top = (locator: typeof push) => locator.evaluate(el => el.getBoundingClientRect().top);
    const face = panel.locator(".emulator-face");
    const ring = panel.locator(".emulator-ring");
    const geometry = async () => Promise.all([top(face), top(push), top(mute), top(sfx), top(log)]);
    expect(await face.boundingBox()).toMatchObject({ width: 204, height: 204 });
    expect(await push.boundingBox()).toMatchObject({ width: 112, height: 112 });
    await expect(ring).toHaveCSS("--channel-width", "46px");
    await expect(status).toHaveText("Powered off");
    const off = await geometry();
    const power = page.getByRole("switch", { name: "Power" });
    await power.click();
    await expect(status).toHaveText("Ready");
    await expect.poll(() => page.evaluate(() => (window as any).wakeRecognitionStarted)).toBe(true);
    await expect(panel.getByText(/On-device wake word ready/)).toHaveCount(0);
    await expect(panel.getByRole("button", { name: "Install English speech pack" })).toHaveCount(0);
    expect(await geometry()).toEqual(off);
    await push.click();
    await expect(status).toHaveText("Listening");
    await expect(panel.getByText(/On-device wake word ready/)).toHaveCount(0);
    expect(await geometry()).toEqual(off);
    await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = 0.2; });
    await expect.poll(() => voiceStarted).toBe(true);
    await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = 0; });
    await expect(status).toHaveText("Thinking");
    speak();
    await expect(status).toHaveText("Speaking");
    expect(await geometry()).toEqual(off);
  });
}

test("Talk segments real worklet PCM, barges in, persists modes and keeps button geometry", async ({ page, server }) => {
  test.setTimeout(60000);
  const messages: string[] = [];
  let frames = 0;
  let nonzeroPcm = false;
  let deviceId = "";
  let socket: any;
  await page.routeWebSocket(/\/device$/, ws => {
    socket = ws;
    ws.onMessage(message => {
      if (typeof message !== "string") { frames++; nonzeroPcm ||= Buffer.from(message).subarray(3).some(v => v !== 0); return; }
      const msg = JSON.parse(message); messages.push(msg.type);
      if (msg.type === "hello") { deviceId = msg.device_id; ws.send(JSON.stringify({ type: "hello" })); }
      if (msg.type === "voice.start") ws.send(JSON.stringify({ type: "ready" }));
    });
  });
  seedRealtimeAgent(server);
  await server.restart();
  await login(page, server);
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  const talk = page.getByRole("complementary", { name: "Talk panel" });
  const handsFree = talk.getByRole("button", { name: "Hands-Free" });
  await expect(handsFree).toBeEnabled();
  if ((await handsFree.getAttribute("aria-pressed")) === "true") await handsFree.click();
  const hold = talk.getByRole("button", { name: "Hold to Talk", exact: true });
  const box = await hold.boundingBox();
  expect(box?.width).toBe(112); expect(box?.height).toBe(112);
  expect(await talk.getByRole("combobox").count()).toBe(0);
  await handsFree.click();
  const start = talk.getByRole("button", { name: "Action: Wake device", exact: true });
  await expect(start).toBeEnabled();
  expect((await start.boundingBox())?.width).toBe(box?.width);
  await start.click();
  await expect(talk.getByRole("button", { name: /Action: (Stop listening|Cancel startup|Cancel processing|Stop reply)/ })).toBeEnabled();
  expect((await talk.getByRole("button", { name: /Action: (Stop listening|Cancel startup|Cancel processing|Stop reply)/ }).boundingBox())?.width).toBe(box?.width);
  const tone = (value: number) => page.evaluate(v => { (window as any).voiceTest.gain.gain.value = v; }, value);
  await page.emulateMedia({ reducedMotion: "reduce" });
  // Keep real capture active while navigating the assistant's phone compositions.
  await expect.poll(() => page.evaluate(() => !!(window as any).voiceTest.gain)).toBe(true);
  for (const theme of ["dark", "light"]) {
    await page.getByLabel("Appearance").selectOption(theme);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator(".assistant-header [role=status]")).toHaveCount(0);
    await expect(talk.locator(".emulator-state")).toHaveText("Listening");
    await capture(page, `phone-${theme}-listening`);
    await page.keyboard.press("Escape");
    await expect(talk.locator(".emulator-state")).toBeHidden();
    await expect(page.getByRole("button", { name: "Action: Stop listening", exact: true })).toBeVisible();
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.getByRole("button", { name: "Expand Voice Assistant" }).click();
  }
  await talk.getByRole("button", { name: "Mute output" }).click();
  await expect(talk.locator(".emulator-state")).toHaveText("Listening · Output muted");
  await talk.getByRole("button", { name: "Unmute output" }).click();

  await expect.poll(() => page.evaluate(() => !!(window as any).voiceTest.gain)).toBe(true);
  await tone(0.2);
  await expect.poll(() => messages.filter(x => x === "voice.start").length).toBe(1);
  await capture(page, "listening");
  await expect.poll(() => frames).toBeGreaterThan(2);
  await tone(0);
  await expect.poll(() => messages.filter(x => x === "voice.end").length).toBe(1);
  await expect(talk.locator(".emulator-state")).toHaveText("Thinking");
  await capture(page, "thinking");
  socket.send(JSON.stringify({ type: "audio.start", sample_rate: 16000 }));
  const playback = Buffer.alloc(32003); playback[0] = 2;
  socket.send(playback);
  await expect(talk.locator(".emulator-state")).toHaveText("Speaking");
  await capture(page, "speaking");
  expect(nonzeroPcm).toBe(true);
  const playbackIndex = await page.evaluate(() => (window as any).voiceTest.all.length - 1);
  await tone(0.2);
  await expect.poll(() => messages.filter(x => x === "voice.start").length).toBe(2);
  expect(messages.slice(-2)).toEqual(["abort", "voice.start"]);
  await expect.poll(() => page.evaluate(i => (window as any).voiceTest.all[i].state, playbackIndex)).toBe("closed");
  expect(await page.evaluate(() => (window as any).voiceTest.tracks[0].readyState)).toBe("live");
  await tone(0);
  await expect.poll(() => messages.filter(x => x === "voice.end").length).toBe(2);
  await talk.getByRole("radio", { name: "Live", exact: true }).click();
  await expect(start).toBeEnabled();
  expect((await start.boundingBox())?.width).toBe(box?.width);
  await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks[0].readyState)).toBe("ended");
  // Realtime uses the same button and real browser media acquisition. The
  // local control stub deliberately never arms a provider session.
  await start.click();
  await expect.poll(() => messages.includes("realtime.start")).toBe(true);
  expect((await talk.getByRole("button", { name: /Action: (Stop listening|Cancel startup|Cancel processing|Stop reply)/ }).boundingBox())?.width).toBe(box?.width);
  await talk.getByRole("button", { name: /Action: (Stop listening|Cancel startup|Cancel processing|Stop reply)/ }).click();
  await expect.poll(() => messages.includes("realtime.stop")).toBe(true);
  await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks[1].readyState)).toBe("ended");
  // Persist distinct per-mode voices through the real owner API.
  const pipelineVoice = await page.evaluate(async id => {
    const settings = await (await fetch(`/api/devices/${id}/speech`)).json();
    const voice = settings.backends.find((backend: any) => backend.id === "piper").voices[0];
    const session = await (await fetch("/api/auth/session")).json();
    const response = await fetch(`/api/devices/${id}/speech`, { method: "PATCH",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": session.csrf_token },
      body: JSON.stringify({ realtime_voice: "cedar", voices: { piper: voice } }) });
    if (!response.ok) throw new Error(`Voice patch failed ${response.status}`);
    return voice;
  }, deviceId);
  await page.reload();
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  await expect(talk.getByRole("radio", { name: "Live", exact: true })).toHaveAttribute("aria-checked", "true");
  await expect(start).toBeEnabled();
  await talk.getByRole("radio", { name: "Pipeline", exact: true }).click();
  await expect(start).toBeEnabled();
  const saved = await page.evaluate(async id => (await fetch(`/api/devices/${id}/speech`)).json(), deviceId);
  expect(saved.voice.mode).toBe("pipeline");
  expect(saved.voice.realtime_voice).toBe("cedar");
  expect(saved.overrides.voices.piper).toBe(pipelineVoice);
  await page.route("**/api/devices", route => route.fulfill({ json: [{
    id: deviceId, name: "Saved browser display name", state: "idle", lastSeen: new Date().toISOString(), config: {},
  }] }));
  await page.getByRole("button", { name: "Devices", exact: true }).click();
  await page.getByText("Saved browser display name", { exact: true }).click();
  await page.getByRole("button", { name: "Override agent voice pipeline defaults", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "Voice pipeline", exact: true });
  await expect(settings.getByRole("combobox", { name: "Voice", exact: true })).toHaveValue(pipelineVoice);
  await settings.getByRole("button", {name:"Close dialog"}).click();
  await talk.getByRole("radio", { name: "Live", exact: true }).click();
  await page.getByRole("button", {name:"Override agent voice pipeline defaults"}).click();
  await expect(settings.getByRole("combobox", { name: "Realtime voice", exact: true })).toHaveValue("cedar");
  await settings.getByLabel("Voice mode").selectOption("pipeline");
  await expect(settings.getByRole("combobox", { name: "Voice", exact: true })).toHaveValue(pipelineVoice);
  await settings.getByRole("button", {name:"Close dialog"}).click();
  await expect(talk.getByRole("radio", { name: "Pipeline" })).toHaveAttribute("aria-checked", "true");
  await start.click();
  await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks.length)).toBe(1);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("switch", { name: "Power", checked: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks[0].readyState)).toBe("ended");
});


test("Pipeline failures release real capture and stale response messages cannot restart playback", async ({ page, server }) => {
  let socket: any;
  const messages: string[] = [];
  await page.routeWebSocket(/\/device$/, ws => {
    socket = ws;
    ws.onMessage(message => {
      if (typeof message !== "string") return;
      const msg = JSON.parse(message); messages.push(msg.type);
      if (msg.type === "hello") ws.send(JSON.stringify({ type: "hello" }));
      if (msg.type === "voice.start") ws.send(JSON.stringify({ type: "ready" }));
    });
  });
  await login(page, server);
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  const talk = page.getByRole("complementary", { name: "Talk panel" });
  const handsFree = talk.getByRole("button", { name: "Hands-Free" });
  await expect(handsFree).toBeEnabled();
  if ((await handsFree.getAttribute("aria-pressed")) !== "true") await handsFree.click();
  const start = talk.getByRole("button", { name: "Action: Wake device", exact: true });
  const tone = (value: number) => page.evaluate(v => { (window as any).voiceTest.gain.gain.value = v; }, value);
  const response = () => {
    socket.send(JSON.stringify({ type: "audio.start", sample_rate: 16000 }));
    const pcm = Buffer.alloc(32003); pcm[0] = 2; socket.send(pcm);
    socket.send(JSON.stringify({ type: "audio.end", follow_up: true }));
  };
  for (const [index, code] of ["SPEECH_UNAVAILABLE", "PIPELINE_ERROR"].entries()) {
    await start.click();
    await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks.length)).toBe(index + 1);
    await tone(0.2);
    await expect.poll(() => messages.filter(m => m === "voice.start").length).toBe(index + 1);
    if (code === "PIPELINE_ERROR") {
      await tone(0);
      await expect.poll(() => messages.includes("voice.end")).toBe(true);
    }
    socket.send(JSON.stringify({ type: "error", code, message: "Synthetic speech boundary failure" }));
    await expect(start).toBeEnabled();
    await expect.poll(() => page.evaluate(i => (window as any).voiceTest.tracks[i].readyState, index)).toBe("ended");
    await expect.poll(() => messages.at(-1)).toBe("abort");
    const contexts = await page.evaluate(() => (window as any).voiceTest.all.length);
    response();
    // A subsequent error is an ordered marker that the stale messages were handled.
    socket.send(JSON.stringify({ type: "error", code, message: "After stale response" }));
    await expect(page.getByRole("alert")).toHaveText("After stale response");
    expect(await page.evaluate(() => (window as any).voiceTest.all.length)).toBe(contexts);
    await expect(start).toBeEnabled();
  }
});

test("device Action cancels a turn and microphone mute stays non-destructive without muting output", async ({ page, server }) => {
  const messages: string[] = [];
  await page.routeWebSocket(/\/device$/, ws => {
    ws.onMessage(message => {
      if (typeof message !== "string") return;
      const { type } = JSON.parse(message);
      messages.push(type);
      if (type === "hello" || type === "voice.start") {
        ws.send(JSON.stringify({ type: type === "hello" ? "hello" : "ready" }));
      }
    });
  });
  await login(page, server);
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  const panel = page.getByRole("complementary", {name: "Talk panel"});
  const wake = panel.getByRole("button", {name: "Action: Wake device"});
  await expect(wake).toBeEnabled();
  await expect(panel.getByText(/On-device wake word/)).toHaveCount(0);
  await wake.click();
  await expect.poll(() => page.evaluate(() => Boolean((window as any).voiceTest.gain))).toBe(true);
  await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = 0.2; });
  await expect.poll(() => messages.includes("voice.start")).toBe(true);
  await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = 0; });
  const cancel = panel.getByRole("button", {name: "Action: Cancel processing"});
  await expect(cancel).toHaveText("push");
  await page.getByRole("button", { name: "Collapse Voice Assistant" }).click();
  await expect(cancel).toHaveText("push");
  await cancel.click();
  await expect.poll(() => messages.at(-1)).toBe("abort");
  await page.getByRole("button", { name: "Expand Voice Assistant" }).click();
  await wake.click();
  await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks.length)).toBe(2);
  const abortCountBeforeMute = messages.filter(m => m === "abort").length;
  await panel.getByRole("button", { name: "Mute microphone", pressed: false }).click();
  await expect(panel.getByRole("button", { name: "Unmute microphone", pressed: true })).toHaveAttribute("aria-pressed", "true");
  await expect(panel.getByRole("button", { name: "Action: Stop listening" })).toBeVisible();
  await expect(panel.getByRole("button", {name: "Mute output"})).toBeEnabled();
  expect(messages.filter(m => m === "abort").length).toBe(abortCountBeforeMute);
  await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks.at(-1)?.readyState)).toBe("live");
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 844});
    await expect(panel.getByRole("button", { name: "Unmute microphone", pressed: true })).toBeVisible();
    await capture(page, `mic-muted-${width}`);
  }
  await page.getByRole("switch", { name: "Power", checked: true }).click();
  await expect(page.getByRole("switch", { name: "Power", checked: false })).toBeVisible();
});

test("Power stays in the upper-right and Action recognizes physical-style gestures", async ({ page, server }) => {
  const gestures: string[] = [];
  await page.routeWebSocket(/\/device$/, socket => {
    socket.onMessage(message => {
      if (typeof message !== "string") return;
      const data = JSON.parse(message);
      if (data.type === "hello") socket.send(JSON.stringify({type: "hello"}));
      if (data.type === "device.button") gestures.push(data.gesture);
    });
  });
  await login(page, server);
  const header = page.locator(".assistant-header");
  await header.getByRole("switch", { name: "Power", checked: false }).click();
  const action = page.getByRole("button", {name: "Action: Wake device"});
  await expect(action).toBeEnabled();
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 844});
    const power = await header.getByRole("switch", { name: "Power", checked: true }).boundingBox();
    const stage = await page.locator(".emulator-stage").boundingBox();
    const heading = await header.locator("h2").boundingBox();
    expect(power!.x).toBeGreaterThan(heading!.x + heading!.width / 2);
    expect(power!.y + power!.height).toBeLessThan(stage!.y);
    expect(power!.x + power!.width).toBeLessThan(width);
    await capture(page, `power-${width}`);
  }
  await action.dblclick();
  await expect.poll(() => gestures.slice()).toEqual(["double_press"]);
  await action.click({clickCount: 3});
  await expect.poll(() => gestures.slice()).toEqual(["double_press", "triple_press"]);
  const box = (await action.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await expect.poll(() => gestures.slice()).toEqual(["double_press", "triple_press", "long_press"]);
  await page.mouse.up();
  await expect(action).toBeEnabled();
  await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks.length)).toBe(0);

  await expect(page.getByText("Action gestures", {exact: true})).toHaveCount(0);
  await action.focus();
  await page.keyboard.press("Space");
  await expect(page.getByRole("button", {name: "Action: Stop listening"})).toBeEnabled();
  await page.keyboard.press("Space");
  await expect(action).toBeEnabled();
});

test("emulator switches and diffused LED channel render on desktop and mobile in both themes", async ({ page, server }) => {
  await page.routeWebSocket(/\/device$/, socket => {
    socket.onMessage(message => {
      if (typeof message === "string" && JSON.parse(message).type === "hello") {
        socket.send(JSON.stringify({ type: "hello" }));
      }
    });
  });
  await login(page, server);
  const power = page.getByRole("switch", { name: "Power" });
  const mute = page.getByRole("button", { name: /^(Mute|Unmute) microphone$/ });
  await expect(power).toHaveAttribute("aria-checked", "false");
  await expect(power.locator('[data-selected="true"]')).toHaveText("Off");
  await expect(mute).toBeDisabled();
  await power.focus();
  await page.keyboard.press("Space");
  await expect(power).toHaveAttribute("aria-checked", "true");
  await expect(power.locator('[data-selected="true"]')).toHaveText("On");
  await expect(mute).toBeEnabled();

  const diffuser = page.locator(".emulator-ring canvas:not(.emulator-gesture-texture)");
  await expect(diffuser).toBeVisible();
  const diffuserAlpha = () => diffuser.evaluate((canvas: HTMLCanvasElement) =>
    canvas.getContext("2d")!.getImageData(canvas.width / 2, 1, 1, 1).data[3]);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect.poll(diffuserAlpha).toBe(0);

  for (const theme of ["light", "dark"]) {
    await page.setViewportSize({ width: 1280, height: 844 });
    await page.getByLabel("Appearance").selectOption(theme);
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 844 });
      const action = page.getByRole("button", { name: "Action: Wake device" });
      await action.focus();
      await page.keyboard.press("Space");
      await expect.poll(diffuserAlpha).toBe(107);
      await capture(page, `emulator-${width}-${theme}`);

      await mute.focus();
      await page.keyboard.press("Space");
      await expect(mute).toBeFocused();
      await expect(mute).toHaveAttribute("aria-pressed", "true");
      await expect(mute).toHaveAccessibleName("Unmute microphone");
      await expect.poll(diffuserAlpha).toBe(107);
      const stopListening = page.getByRole("button", { name: "Action: Stop listening" });
      await expect(stopListening).toBeVisible();
      if (width === 390 && theme === "dark") await capture(page, "emulator-390-dark-muted");
      await page.keyboard.press("Enter");
      await expect(mute).toHaveAttribute("aria-pressed", "false");
      await expect(mute).toHaveAccessibleName("Mute microphone");
      await expect(stopListening).toBeEnabled();
      await stopListening.click();
      await expect(action).toBeEnabled();
    }
  }
  await power.click();
  await expect(power).toHaveAttribute("aria-checked", "false");
  await expect.poll(diffuserAlpha).toBe(0);
});

test("local speech pack requires an explicit install and respects mute while downloading", async ({ page, server }) => {
  await page.routeWebSocket(/\/device$/, socket => {
    socket.onMessage(message => {
      if (typeof message === "string" && JSON.parse(message).type === "hello")
        socket.send(JSON.stringify({ type: "hello" }));
    });
  });
  await page.addInitScript(() => {
    const fixture = {
      installs: 0, starts: 0, remoteStarts: 0, available: false,
      installOptions: {} as { langs?: string[]; processLocally?: boolean },
      activation: false,
      installsAtClickEnd: 0,
      complete: (_result: "false" | "available" | "reject") => {},
    };
    Object.assign(window, { wakeFixture: fixture });
    Object.defineProperty(navigator, "userAgentData", {
      configurable: true, value: { brands: [{ brand: "Google Chrome" }] },
    });
    window.addEventListener("click", event => {
      const button = (event.target as Element)?.closest("button");
      if (/^(Install|Installing) English speech pack/.test(button?.textContent ?? ""))
        fixture.installsAtClickEnd = fixture.installs;
    });
    class Speech extends EventTarget {
      static async available() { return fixture.available ? "available" : "downloadable"; }
      static install(options: typeof fixture.installOptions) {
        fixture.installs++;
        fixture.installOptions = options;
        fixture.activation = navigator.userActivation.isActive;
        return new Promise<boolean>((resolve, reject) => {
          fixture.complete = result => {
            fixture.available = result === "available";
            if (result === "reject") reject(new DOMException("Installation blocked", "NotAllowedError"));
            else resolve(false);
          };
        });
      }
      processLocally = false;
      start() {
        fixture.starts++;
        if (!this.processLocally) fixture.remoteStarts++;
        this.dispatchEvent(new Event("start"));
      }
      abort() {}
    }
    Object.defineProperty(window, "SpeechRecognition", { configurable: true, value: Speech });
  });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await login(page, server);
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  const panel = page.getByRole("complementary", { name: "Talk panel" });
  const install = panel.getByRole("button", { name: "Install English speech pack", exact: true });
  const mute = panel.getByRole("button", { name: /^(Mute|Unmute) microphone$/ });
  const stats = () => page.evaluate(() => (window as unknown as {
    wakeFixture: { installs: number; starts: number; remoteStarts: number };
  }).wakeFixture);
  const finish = (result: "false" | "available" | "reject") => page.evaluate(value => (window as unknown as {
    wakeFixture: { complete: (result: typeof value) => void };
  }).wakeFixture.complete(value), result);
  await expect(install).toBeVisible();
  await expect(panel.getByRole("button", { name: "Action: Wake device" })).toBeEnabled();
  expect(await stats()).toMatchObject({ installs: 0, starts: 0 });
  for (const theme of ["light", "dark"]) {
    await page.setViewportSize({ width: 1280, height: 844 });
    await page.getByLabel("Appearance").selectOption(theme);
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await expect(install).toBeInViewport();
      await capture(page, `wake-pack-${width}-${theme}`);
    }
  }
  await page.getByRole("button", {name:"Collapse Voice Assistant"}).click();
  const active = page.locator("[data-agent-id]").filter({has:page.locator(".pill", {hasText:/^Default$/})});
  const name = await active.getByRole("button", {name:/^Talk with /}).getAttribute("aria-label");
  await openAgentAction(page, `Wake word for ${name!.slice("Talk with ".length)}`);
  const wakeDialog = page.getByRole("dialog", {name:"Wake word"});
  await wakeDialog.getByLabel("English wake phrase").fill("hello computer");
  await wakeDialog.getByRole("button", { name: "Save", exact: true }).click();
  const activeId = await active.getAttribute("data-agent-id");
  await expect.poll(() => page.evaluate(id => localStorage.getItem(`vauxr.browser.wakePhrase.${encodeURIComponent(id!)}`), activeId))
    .toBe("hello computer");
  await page.getByRole("button", {name:"Expand Voice Assistant"}).click();
  await install.click();
  await expect(panel.getByRole("button", { name: "Installing English speech pack…" })).toBeDisabled();
  expect(await stats()).toMatchObject({
    installs: 1, starts: 0, activation: true, installsAtClickEnd: 1,
    installOptions: { langs: ["en-US"], processLocally: true },
  });
  await expect(panel.getByText(/on-device English speech pack enables wake words/)).toBeVisible();
  await capture(page, "wake-pack-390-dark-installing");
  await finish("reject");
  await expect(panel.getByText(/Chrome could not install.*NotAllowedError: Installation blocked/)).toBeVisible();
  await install.click();
  await finish("false");
  await expect(panel.getByText(/Chrome did not install.*returned false; availability: downloadable/)).toBeVisible();
  await install.click();
  await mute.click();
  await finish("available");
  await expect(panel.getByText(/wake word ready/)).toHaveCount(0);
  expect(await stats()).toMatchObject({ installs: 3, starts: 0 });
  await mute.click();
  await expect.poll(() => stats()).toMatchObject({ installs: 3, starts: 1, remoteStarts: 0 });
  await expect(panel.getByText(/wake word ready/)).toHaveCount(0);
  await page.setViewportSize({ width: 1280, height: 844 });
  await page.getByRole("button", { name: "Show log" }).click();
  const log = page.getByRole("region", { name: "Log", exact: true });
  await expect(log).toContainText("install() rejected: NotAllowedError: Installation blocked");
  await expect(log).toContainText("install() returned false; availability: downloadable");
  await expect(log).toContainText("install() returned false; availability: available");
});

test("Log docks in the center on desktop and below Voice Assistant controls on mobile", async ({ page, server }) => {
  await page.setViewportSize({ width: 1280, height: 844 });
  await login(page, server);
  const assistant = page.locator("#voice-assistant");
  const toggle = assistant.getByRole("button", { name: "Show log" });
  const log = page.getByRole("region", { name: "Log", exact: true });
  await expect(log).toHaveCount(0);
  if (!(await toggle.isVisible())) await page.getByRole("button", { name: "Expand Voice Assistant" }).click();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await capture(page, "log-1280-closed");
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  await expect(page.getByRole("switch", {name: "Power", checked: true})).toBeVisible();
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await toggle.click();
  const close = log.getByRole("button", { name: "Close Log" });
  await expect(close).toBeFocused();
  const hideToggle = assistant.getByRole("button", { name: "Hide log" });
  await expect(hideToggle).toHaveAttribute("aria-expanded", "true");
  await expect(hideToggle).toHaveAttribute("title", "Hide log");
  for (const button of [hideToggle, close, assistant.getByRole("button", { name: "Collapse Voice Assistant" })]) {
    const icon = button.locator('svg[viewBox="0 0 16 16"][aria-hidden="true"]');
    await expect(icon).toHaveCSS("display", "block");
    const buttonBox = (await button.boundingBox())!;
    const iconBox = (await icon.boundingBox())!;
    expect(buttonBox.width).toBe(buttonBox.height);
    expect(iconBox.x + iconBox.width / 2).toBeCloseTo(buttonBox.x + buttonBox.width / 2, 0);
    expect(iconBox.y + iconBox.height / 2).toBeCloseTo(buttonBox.y + buttonBox.height / 2, 0);
  }
  const center = await page.locator(".workspace").boundingBox();
  const desk = await log.boundingBox();
  expect(desk?.x).toBe(center?.x);
  expect(desk?.width).toBe(center?.width);
  expect(desk!.y + desk!.height).toBe(center!.y + center!.height);
  await capture(page, "log-1280-open");
  const resize = log.getByRole("separator", { name: "Resize Log" });
  await resize.press("ArrowUp");
  await expect(resize).toHaveAttribute("aria-valuenow", "256");
  const grip = (await resize.boundingBox())!;
  await page.mouse.move(grip.x + grip.width / 2, grip.y + 7);
  await page.mouse.down();
  await page.mouse.move(grip.x + grip.width / 2, grip.y - 41);
  await page.mouse.up();
  await expect(resize).toHaveAttribute("aria-valuenow", "304");
  await resize.press("Home");
  await expect(resize).toHaveAttribute("aria-valuenow", "160");
  await resize.press("End");
  await expect(resize).toHaveAttribute("aria-valuenow", "506");
  await resize.press("ArrowDown");
  await capture(page, "log-1280-resized");
  await page.getByLabel("Appearance").selectOption("light");
  const resized = await log.boundingBox();
  await log.getByRole("tab", { name: "Monitor" }).click();
  const graph = log.getByRole("img", { name: "Recent microphone level, calibrated noise floor and quiet threshold" });
  await expect(graph).toHaveCSS("background-color", "rgb(239, 237, 245)");
  const lag = log.locator(".mic-monitor-lag");
  const mic = log.locator('[data-trace="micRms"]');
  expect((await lag.boundingBox())!.y).toBe((await mic.boundingBox())!.y);
  expect(await log.boundingBox()).toEqual(resized);
  await log.getByRole("tab", { name: "Monitor" }).press("ArrowLeft");
  await expect(log.getByRole("tab", { name: "Log" })).toBeFocused();
  await log.getByRole("button", { name: "Copy", exact: true }).click();
  await expect(log.getByText("Log copied.")).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toMatch(/TX|SYS|RX/);
  await log.getByRole("button", { name: "Clear", exact: true }).click();
  await expect(log.getByText("No events recorded in this browser session.")).toBeVisible();
  await close.click();
  await expect(toggle).toBeFocused();

  await page.getByLabel("Appearance").selectOption("dark");
  await page.setViewportSize({ width: 390, height: 844 });
  await capture(page, "log-390-closed");
  await toggle.click();
  await expect(assistant.getByRole("region", { name: "Log", exact: true })).toBeVisible();
  const phone = (await log.boundingBox())!;
  expect(phone.y + phone.height).toBeCloseTo(834, 0);
  expect(phone.x).toBeGreaterThanOrEqual(0);
  expect(phone.x + phone.width).toBeLessThanOrEqual(390);
  await capture(page, "log-390-open");
  await log.getByRole("tab", { name: "Monitor" }).click();
  await expect(graph).toHaveCSS("background-color", "rgb(36, 37, 43)");
  // Exercise wider text metrics without depending on the runner's installed fonts.
  await page.addStyleTag({ content: ".mic-monitor-values [data-trace] dt { letter-spacing: 1px; }" });
  for (const label of ["Noise Floor", "Speaking Gate"]) {
    const term = log.getByText(label, { exact: true });
    await expect(term).toBeVisible();
    expect(await term.evaluate(el => {
      const text = document.createRange();
      text.selectNodeContents(el);
      const box = el.getBoundingClientRect();
      return [...text.getClientRects()].every(rect => rect.right <= box.right + 1)
        && box.height <= parseFloat(getComputedStyle(el).lineHeight) + 1;
    }), `${label} fits on one line`).toBe(true);
  }
  await expect(log.getByText(/^Lag ·/)).toBeVisible();
  const mobileLag = (await lag.boundingBox())!;
  const mobileMic = (await mic.boundingBox())!;
  expect(mobileLag.y).toBeGreaterThan(mobileMic.y);
  const readouts = (await log.locator(".mic-monitor-values").boundingBox())!;
  expect(mobileLag.width).toBeCloseTo(readouts.width);
  expect(await log.boundingBox()).toEqual(phone);
  await resize.press("End");
  await expect(resize).toHaveAttribute("aria-valuenow", "506");
  await capture(page, "log-390-resized");
  await resize.press("Escape");
  await expect(log).toHaveCount(0);
  await expect(toggle).toBeFocused();
});

test("Monitor reads local idle calibration only with permission and clears on mute", async ({ page, server }) => {
  await page.setViewportSize({ width: 1280, height: 844 });
  await login(page, server);
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  await expect(page.getByRole("switch", {name: "Power", checked: true})).toBeVisible();
  await page.getByRole("button", { name: "Show log" }).click();
  await page.getByRole("tab", { name: "Monitor" }).click();
  const monitor = page.getByRole("tabpanel", { name: "Monitor" });
  await expect(monitor.getByText("—")).toHaveCount(4);
  expect(await page.evaluate(() => (window as any).voiceTest.tracks.length)).toBe(0);

  await page.context().grantPermissions(["microphone"], { origin: server.origin });
  await expect.poll(() => page.evaluate(() => (window as any).voiceTest.tracks.length)).toBe(1);
  await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = Math.SQRT2 * 0.005; });
  await expect(monitor.locator('[data-trace="micRms"] dd')).toHaveText("-46 dBFS");
  await expect(monitor.getByText("0 ms", { exact: true })).toBeVisible();
  const pill = monitor.getByText("SPEAKING", { exact: true });
  const graph = monitor.getByRole("img");
  await expect(pill).toBeHidden();
  await expect(pill).toHaveAttribute("aria-hidden", "true");
  const geometry = () => Promise.all([pill.boundingBox(), graph.boundingBox(), monitor.boundingBox()]);
  const quietGeometry = await geometry();
  const lag = monitor.locator(".mic-monitor-lag");
  const track = lag.locator(".mic-monitor-lag-track");
  const lagBox = (await lag.boundingBox())!;
  const trackBox = (await track.boundingBox())!;
  const pillBox = (await pill.boundingBox())!;
  expect(trackBox.x).toBeCloseTo(lagBox.x);
  expect(trackBox.width).toBeCloseTo(lagBox.width);
  expect(pillBox.x + pillBox.width).toBeCloseTo(lagBox.x + lagBox.width);
  expect(pillBox.y + pillBox.height).toBeLessThanOrEqual(trackBox.y);

  await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = Math.SQRT2 * 0.138; });
  await expect(pill).toBeVisible();
  await expect(pill).toHaveAttribute("aria-hidden", "false");
  expect(await geometry()).toEqual(quietGeometry);
  await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = Math.SQRT2 * 0.005; });
  await expect(pill).toBeHidden();
  expect(await geometry()).toEqual(quietGeometry);
  await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = Math.SQRT2 * 0.138; });
  await expect(pill).toBeVisible();

  await page.getByRole("button", { name: "Mute microphone", exact: true }).click();
  await expect(pill).toBeHidden();
  await expect(pill).toHaveAttribute("aria-hidden", "true");
  await expect(monitor.getByText("—")).toHaveCount(4);
  expect(await page.evaluate(() => (window as any).voiceTest.tracks[0].readyState)).toBe("ended");
});

test("Chat opens at the latest message and follows only near the bottom", async ({ page, server }) => {
  let sendTranscript: (text: string, type?: "transcript" | "transcript.reply") => void;
  await page.routeWebSocket(/\/device$/, socket => {
    sendTranscript = (text, type = "transcript") => socket.send(JSON.stringify({ type, text }));
    socket.onMessage(message => {
      if (typeof message === "string" && JSON.parse(message).type === "hello")
        socket.send(JSON.stringify({ type: "hello" }));
    });
  });
  await page.setViewportSize({ width: 1280, height: 844 });
  await login(page, server);
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  const assistant = page.getByRole("region", { name: "Voice Assistant" })
    .or(page.getByRole("dialog", { name: "Voice Assistant" }));
  const chat = assistant.locator(".chat-card");
  const heading = chat.getByText("Chat", { exact: true });
  const list = chat.locator("ul");
  const composer = chat.getByRole("textbox", { name: "Message", exact: true });
  const transcript = (count: number) => Array.from({ length: count }, (_, i) => `Transcript line ${i + 1}`).join("\n");
  const distance = () => list.evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop);
  const scroll = (position: "top" | "near-bottom") => list.evaluate((el, position) => {
    el.scrollTop = position === "top" ? 0 : el.scrollHeight - el.clientHeight - 20;
    el.dispatchEvent(new Event("scroll"));
  }, position);

  await expect(chat).not.toHaveAttribute("open");
  await expect(composer).toBeHidden();
  await expect.poll(() => typeof sendTranscript).toBe("function");
  sendTranscript!(transcript(30));
  await expect(list).toContainText("Transcript line 30");
  await heading.click();
  await expect(composer).toHaveAttribute("placeholder", "Message…");
  await expect(list).toContainText("You: Transcript line 1");
  sendTranscript!("Spoken reply", "transcript.reply");
  await expect(list.getByText("Agent: Spoken reply", { exact: true })).toBeVisible();
  await expect.poll(distance).toBeLessThanOrEqual(1);
  sendTranscript!(transcript(40));
  await expect(list).toContainText("Transcript line 40");
  await expect(list.getByText("Agent: Spoken reply", { exact: true })).toHaveCount(1);
  await expect.poll(distance).toBeLessThanOrEqual(1);
  await scroll("top");
  sendTranscript!(transcript(50));
  await expect(list).toContainText("Transcript line 50");
  expect(await list.evaluate(el => el.scrollTop)).toBe(0);
  await scroll("near-bottom");
  expect(await distance()).toBeCloseTo(20, 0);
  sendTranscript!(transcript(60));
  await expect(list).toContainText("Transcript line 60");
  await expect.poll(distance).toBeLessThanOrEqual(1);
  await scroll("top");
  await heading.click();
  await heading.click();
  await expect.poll(distance).toBeLessThanOrEqual(1);

  for (const theme of ["light", "dark"]) {
    await page.setViewportSize({ width: 1280, height: 844 });
    await page.getByLabel("Appearance").selectOption(theme);
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await expect(composer).toBeVisible();
      await composer.scrollIntoViewIfNeeded();
      await capture(page, `chat-${width}-${theme}`);
    }
  }
});

test("cold startup prewarms once, stays dark until hello, and reconnects silently", async ({ page, server }) => {
  await page.addInitScript(() => {
    const boot = { buffers: 0, starts: [] as number[] };
    Object.assign(window, { boot });
    const create = BaseAudioContext.prototype.createBuffer;
    BaseAudioContext.prototype.createBuffer = function(channels, length, rate) {
      if (length === 24000 && rate === 16000) boot.buffers++;
      return create.call(this, channels, length, rate);
    };
    const start = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function(when, offset, duration) {
      if (this.buffer?.length === 24000 && this.buffer.sampleRate === 16000)
        boot.starts.push((when ?? 0) - this.context.currentTime);
      if (duration !== undefined) start.call(this, when, offset, duration);
      else if (offset !== undefined) start.call(this, when, offset);
      else start.call(this, when);
    };
  });
  let helloCount = 0;
  let hello!: () => void;
  let drop!: () => void;
  let deny!: () => void;
  await page.routeWebSocket(/\/device$/, ws => {
    ws.onMessage(raw => {
      if (typeof raw !== "string" || JSON.parse(raw).type !== "hello") return;
      helloCount++;
      hello = () => ws.send(JSON.stringify({ type: "hello" }));
      drop = () => { void ws.close({ code: 1011 }); };
      deny = () => ws.send(JSON.stringify({ type: "error", code: "UNAUTHORIZED", message: "Startup rejected" }));
    });
  });
  await login(page, server);
  const power = page.getByRole("switch", { name: "Power" });
  const wheel = page.locator(".emulator-face");
  const ring = wheel.locator(".emulator-ring canvas").first();
  const lit = () => ring.evaluate((canvas: HTMLCanvasElement) => {
    const pixels = canvas.getContext("2d")!.getImageData(0, 0, canvas.width, canvas.height).data;
    return pixels.some((alpha, i) => i % 4 === 3 && alpha > 10);
  });
  const boot = () => page.evaluate(() => (window as unknown as { boot: { buffers: number; starts: number[] } }).boot);
  await power.click();
  await expect.poll(() => helloCount).toBe(1);
  expect(await boot()).toEqual({ buffers: 1, starts: [] });
  expect(await lit()).toBe(false);
  const before = await wheel.boundingBox();
  hello();
  await expect.poll(async () => (await boot()).starts.length).toBe(1);
  expect((await boot()).starts[0]).toBeGreaterThan(.02);
  await expect.poll(lit).toBe(true);
  const after = await wheel.boundingBox();
  expect(after).toEqual(before);

  drop();
  await expect.poll(() => helloCount).toBe(2);
  await expect.poll(lit).toBe(true); // Reconnect retains its red scan.
  hello();
  await expect.poll(lit).toBe(false);
  expect((await boot()).starts).toHaveLength(1);

  await power.click();
  await expect(power).not.toBeChecked();
  await power.click();
  await expect.poll(() => helloCount).toBe(3);
  await page.emulateMedia({ reducedMotion: "reduce" });
  hello();
  await expect.poll(async () => (await boot()).starts.length).toBe(2);
  // Allow the scheduled lead to elapse. Reduced motion still plays the cue,
  // but must not paint any frames of the startup ripple.
  await page.waitForTimeout(120);
  expect(await lit()).toBe(false);

  await power.click();
  await expect(power).not.toBeChecked();
  await power.click();
  await expect.poll(() => helloCount).toBe(4);
  deny();
  await expect(page.getByText("Voice needs attention", { exact: true })).toBeVisible();
  await expect.poll(lit).toBe(true);
  expect((await boot()).starts).toHaveLength(2);
});

test("local sound effects stay off across reload without muting Pipeline voice", async ({ page, server }) => {
  await page.addInitScript(() => {
    const buffers: number[] = [];
    Object.assign(window, { sfxTestBuffers: buffers });
    const create = BaseAudioContext.prototype.createBuffer;
    BaseAudioContext.prototype.createBuffer = function(channels, length, rate) {
      buffers.push(length);
      return create.call(this, channels, length, rate);
    };
  });
  let reply!: (hasPcm: boolean) => void;
  let ended = 0;
  await page.routeWebSocket(/\/device$/, ws => {
    ws.onMessage(raw => {
      if (typeof raw !== "string") return;
      const {type} = JSON.parse(raw);
      if (type === "hello") ws.send(JSON.stringify({type:"hello"}));
      if (type === "voice.start") ws.send(JSON.stringify({type:"ready"}));
      if (type === "voice.end") ended++;
    });
    reply = hasPcm => {
      ws.send(JSON.stringify({type:"audio.start", sample_rate:16000}));
      if (hasPcm) {
        const frame = Buffer.alloc(3203);
        frame[0] = 2;
        for (let i = 3; i < frame.length; i += 2) frame.writeInt16LE(Math.round(800 * Math.sin(i / 9)), i);
        ws.send(frame);
      }
      ws.send(JSON.stringify({type:"audio.end", follow_up:false}));
    };
  });
  await login(page, server);
  const disable = page.getByRole("button", {name:"Disable sound effects"});
  const enable = page.getByRole("button", {name:"Enable sound effects"});
  const buffers = () => page.evaluate(() => (window as unknown as {sfxTestBuffers: number[]}).sfxTestBuffers);
  await expect(disable).toHaveAttribute("aria-pressed","true");
  await disable.focus();
  await page.keyboard.press("Space");
  await expect(enable).toBeFocused();
  await expect(enable).toHaveAttribute("aria-pressed","false");
  await expect(enable).toHaveAttribute("title","Enable sound effects");
  await page.reload();
  await expect(enable).toHaveAttribute("aria-pressed","false");
  const power = page.getByRole("switch",{name:"Power"});
  await power.click();
  const ready = page.getByRole("button",{name:"Action: Wake device"});
  await expect(ready).toBeEnabled();
  const mute = page.getByRole("button",{name:"Mute microphone"});
  const wheel = page.locator(".emulator-face");
  for (const compact of [false,true]) {
    const expand = page.getByRole("button",{name:"Expand Voice Assistant"});
    const collapse = page.getByRole("button",{name:"Collapse Voice Assistant"});
    if (compact && await collapse.isVisible()) await collapse.click();
    if (!compact && await expand.isVisible()) await expand.click();
    const [face, mic, note] = await Promise.all([wheel.boundingBox(),mute.boundingBox(),enable.boundingBox()]);
    expect(mic).toMatchObject({width:44,height:44});
    if (compact) {
      expect(note).toMatchObject({width:44,height:44,y:mic!.y});
      expect(mic!.y).toBeGreaterThanOrEqual(face!.y+face!.height);
      expect(note!.x).toBeGreaterThan(mic!.x);
    } else {
      expect(note).toMatchObject({width:44,height:44,x:mic!.x});
      expect(mic!.x).toBeGreaterThanOrEqual(face!.x+face!.width);
      expect(note!.y).toBeGreaterThan(mic!.y);
    }
  }
  await page.getByRole("button",{name:"Expand Voice Assistant"}).click();
  await ready.dblclick();
  await page.waitForTimeout(400);
  await ready.focus();
  await page.keyboard.press("Space");
  const stop = page.getByRole("button",{name:"Action: Stop listening"});
  await expect(stop).toBeEnabled();
  await stop.focus();
  await page.keyboard.press("Space");
  await expect(ready).toBeEnabled();
  const sendUtterance = async (n: number) => {
    await ready.focus();
    await page.keyboard.press("Space");
    await expect(stop).toBeEnabled();
    await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = .2; });
    await page.waitForTimeout(250);
    await page.evaluate(() => { (window as any).voiceTest.gain.gain.value = 0; });
    await expect.poll(() => ended).toBe(n);
  };
  await sendUtterance(1);
  reply(false);
  await expect(ready).toBeEnabled();
  expect(await buffers()).toEqual([]);
  await sendUtterance(2);
  reply(true);
  await expect.poll(buffers).toEqual([1600]);
  await expect(page.getByRole("button",{name:"Mute output"})).toBeEnabled();
});

test("boot chime and ripple play once per explicit power cycle, not on automatic reconnect", async ({ page, server }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.addInitScript(() => {
    const boot = { chimes: 0, rippleFrames: 0 };
    Object.assign(window, { bootTest: boot });
    const create = BaseAudioContext.prototype.createBuffer;
    BaseAudioContext.prototype.createBuffer = function(channels, length, rate) {
      if (channels === 1 && length === 24000 && rate === 16000) boot.chimes++;
      return create.call(this, channels, length, rate);
    };
    const paint = CanvasRenderingContext2D.prototype.putImageData;
    CanvasRenderingContext2D.prototype.putImageData = function(...args: Parameters<typeof paint>) {
      // The base ring uses image data only for lake ripples, not its steady or connecting gradient.
      if (this.canvas.matches(".emulator-ring > canvas:first-child")) boot.rippleFrames++;
      return Reflect.apply(paint, this, args);
    };
  });

  let hellos = 0;
  let drop!: () => Promise<void>;
  let authenticateRetry!: () => void;
  await page.routeWebSocket(/\/device$/, ws => {
    ws.onMessage(raw => {
      if (typeof raw !== "string" || JSON.parse(raw).type !== "hello") return;
      const authenticate = () => ws.send(JSON.stringify({ type: "hello" }));
      hellos++;
      if (hellos === 1) drop = () => ws.close({ code: 1012, reason: "test restart" });
      if (hellos === 2) authenticateRetry = authenticate;
      else authenticate();
    });
  });
  await login(page, server);
  const power = page.getByRole("switch", { name: "Power" });
  const stage = page.locator(".emulator-stage");
  const sampleBoot = () => page.evaluate(() => (window as unknown as {
    bootTest: { chimes: number; rippleFrames: number };
  }).bootTest);
  await power.click();
  await expect(stage).toHaveAttribute("data-state", "idle");
  await expect.poll(async () => (await sampleBoot()).chimes).toBe(1);
  await expect.poll(async () => (await sampleBoot()).rippleFrames).toBeGreaterThan(0);

  await drop();
  await expect.poll(() => hellos).toBe(2);
  await expect(power).toHaveAttribute("aria-checked", "true");
  await expect(stage).toHaveAttribute("data-state", "connecting");
  const beforeRetry = await sampleBoot();
  authenticateRetry();
  await expect(stage).toHaveAttribute("data-state", "idle");
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  expect(await sampleBoot()).toEqual({ chimes: 1, rippleFrames: beforeRetry.rippleFrames });

  await power.click();
  await expect(power).toHaveAttribute("aria-checked", "false");
  await expect(stage).toHaveAttribute("data-state", "disconnected");
  await power.click();
  await expect(stage).toHaveAttribute("data-state", "idle");
  await expect.poll(() => hellos).toBe(3);
  await expect.poll(async () => (await sampleBoot()).chimes).toBe(2);
  await expect.poll(async () => (await sampleBoot()).rippleFrames).toBeGreaterThan(beforeRetry.rippleFrames);
});

for (const width of [390, 1366]) {
  for (const theme of ["light", "dark"] as const) {
    test(`Browser voice choices stay fixed at ${width}px in ${theme}`, async ({ page, server }) => {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 768 });
      await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
      const starts: Record<string, unknown>[] = [];
      let pcmFrames = 0;
      await page.routeWebSocket(/\/device$/, ws => {
        ws.onMessage(message => {
          if (typeof message !== "string") { pcmFrames++; return; }
          const payload = JSON.parse(message);
          if (payload.type === "hello") ws.send(JSON.stringify({ type: "hello" }));
          if (payload.type === "realtime.start") starts.push(payload);
        });
      });
      seedRealtimeAgent(server);
      await server.restart();
      await login(page, server);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const expand = page.getByRole("button", { name: "Expand Voice Assistant" });
      if (await expand.isVisible()) await expand.click();
      await page.getByRole("switch", { name: "Power", checked: false }).click();
      const talk = page.getByRole("complementary", { name: "Talk panel" });
      const choice = (name: string) => talk.getByRole("radio", { name, exact: true });
      const handsFree = talk.getByRole("button", { name: "Hands-Free" });
      const wake = talk.getByRole("button", { name: "Action: Wake device", exact: true });
      await expect(handsFree).toBeEnabled();
      const groups = talk.getByRole("radiogroup");
      async function geometry() {
        return groups.evaluateAll(elements => elements.map(el => {
          const { x, y, width, height } = el.getBoundingClientRect();
          const panel = el.closest(".voice-settings")!.getBoundingClientRect();
          return { x: x - panel.x, y: y - panel.y, width, height };
        }));
      }
      await groups.first().scrollIntoViewIfNeeded();
      const before = await geometry();
      expect(before).toHaveLength(2);
      expect(before.every(box => box.x >= 0 && box.x + box.width <= width)).toBe(true);
      if ((await handsFree.getAttribute("aria-pressed")) === "true") await handsFree.click();
      await expect(handsFree).toHaveAttribute("aria-pressed", "false");
      expect(await geometry()).toEqual(before);

      await choice("WebRTC").click();
      await expect(choice("Pipeline")).toHaveAttribute("aria-checked", "true");
      await expect(handsFree).toHaveAttribute("aria-pressed", "true");
      await expect(handsFree).toBeDisabled();
      expect(await geometry()).toEqual(before);
      await capture(page, `pipeline-webrtc-${width}-${theme}`);
      await wake.click();
      await expect.poll(() => starts[0]).toMatchObject({ mode: "standard", startup_id: expect.any(Number) });
      expect(pcmFrames).toBe(0);
      await talk.getByRole("button", { name: /Action: (Stop listening|Cancel startup)/ }).click();

      await choice("Live").click();
      await expect(choice("WebSocket")).toBeDisabled();
      await expect(choice("WebRTC")).toHaveAttribute("aria-checked", "true");
      await expect(handsFree).toHaveAttribute("aria-pressed", "true");
      await expect(handsFree).toBeDisabled();
      expect(await geometry()).toEqual(before);
      await choice("Pipeline").click();
      await expect(choice("WebSocket")).toBeEnabled();
      await choice("WebSocket").click();
      await expect(handsFree).toBeEnabled();
      await expect(handsFree).toHaveAttribute("aria-pressed", "false");
      expect(await geometry()).toEqual(before);
    });
  }
}
