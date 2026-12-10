// Real Chromium Opus/RTP and the production hook, with a synthetic local sender.
// Synthetic microphone and speaker tones; no provider traffic, recordings or traces.
import { test, expect, login, seedRealtimeAgent } from "./auth-fixture";

test("realtime playback survives transcript overlap and restart with bounded diagnostics", async ({ page, server }) => {
  test.setTimeout(60000);
  await page.addInitScript(() => {
    const state = { peers: [] as RTCPeerConnection[], contexts: [] as AudioContext[], mic: undefined as OscillatorNode | undefined, tap: undefined as AnalyserNode | undefined };
    (window as any).loopback = state;
    navigator.mediaDevices.getUserMedia = async () => {
      const ctx = new AudioContext(); state.contexts.push(ctx);
      const destination = ctx.createMediaStreamDestination();
      const tone = ctx.createOscillator(); tone.frequency.value = 660;
      const gain = ctx.createGain(); gain.gain.value = .25;
      tone.connect(gain).connect(destination); tone.start();
      state.mic = tone;
      await ctx.resume();
      return destination.stream;
    };
    (window as any).answerLoopback = async (offer: RTCSessionDescriptionInit) => {
      const pc = new RTCPeerConnection(); state.peers.push(pc);
      const ctx = new AudioContext(); state.contexts.push(ctx);
      const tone = ctx.createOscillator(); tone.frequency.value = 440;
      const gain = ctx.createGain(); gain.gain.value = .1;
      const destination = ctx.createMediaStreamDestination();
      tone.connect(gain).connect(destination); tone.start(); await ctx.resume();
      pc.ontrack = ({ track }) => {
        const analyser = ctx.createAnalyser();
        const sink = ctx.createGain();
        sink.gain.value = 0;
        ctx.createMediaStreamSource(new MediaStream([track])).connect(analyser).connect(sink).connect(ctx.destination);
        state.tap = analyser;
      };
      pc.addTrack(destination.stream.getAudioTracks()[0], destination.stream);
      pc.ondatachannel = e => { e.channel.onmessage = () => {}; };
      await pc.setRemoteDescription(offer);
      await pc.setLocalDescription(await pc.createAnswer());
      if (pc.iceGatheringState !== "complete") await new Promise<void>(resolve => {
        pc.onicegatheringstatechange = () => { if (pc.iceGatheringState === "complete") resolve(); };
      });
      return { type: pc.localDescription!.type, sdp: pc.localDescription!.sdp };
    };
  });
  let socket: any;
  await page.routeWebSocket(/\/device$/, ws => {
    socket = ws;
    ws.onMessage(raw => {
      if (typeof raw !== "string") return;
      const message = JSON.parse(raw);
      if (message.type === "hello") ws.send(JSON.stringify({ type: "hello" }));
      if (message.type === "realtime.start") ws.send(JSON.stringify({ type: "realtime.armed" }));
    });
  });
  await page.route("**/device/webrtc/offer", async route => {
    const body = route.request().postDataJSON();
    const answer = await page.evaluate(offer => (window as any).answerLoopback(offer), { type: "offer", sdp: body.sdp });
    await route.fulfill({ json: answer });
    expect(Object.keys(body).sort()).toEqual(["device_id", "sdp", "type"]);
  });
  seedRealtimeAgent(server);
  await server.restart();
  await login(page, server);
  await page.getByRole("switch", { name: "Power", checked: false }).click();
  const talk = page.getByRole("complementary", { name: "Talk panel" });
  await talk.getByRole("button", { name: "Disable sound effects" }).click();
  await expect(talk.getByRole("button", { name: "Enable sound effects" })).toHaveAttribute("aria-pressed", "false");
  await talk.getByRole("radio", { name: "Live hands-free", exact: true }).click();
  await page.evaluate(() => (window as any).vauxrRealtimeDiagnostics.enable());
  const snapshot = () => page.evaluate(() => (window as any).vauxrRealtimeDiagnostics.snapshot().entries);
  for (let cycle = 0; cycle < 2; cycle++) {
    await page.evaluate(() => (window as any).vauxrRealtimeDiagnostics.clear());
    await talk.getByRole("button", { name: "Action: Wake device", exact: true }).click();
    await expect.poll(async () => (await snapshot()).some((e: any) => e.event === "playback.playing")).toBe(true);
    await expect.poll(async () => (await snapshot()).filter((e: any) => e.event === "inbound-rtp").length).toBeGreaterThanOrEqual(2);
    const send = (message: Record<string, unknown>) => socket.send(JSON.stringify(message));
    const micStats = () => page.evaluate(async () => {
      const stats = await (window as any).loopback.peers.at(-1).getStats();
      const inbound = [...stats.values()].find(s => s.type === "inbound-rtp" && s.kind === "audio");
      const tap = (window as any).loopback.tap as AnalyserNode;
      const pcm = new Float32Array(tap.fftSize);
      tap.getFloatTimeDomainData(pcm);

      return { packets: inbound?.packetsReceived ?? 0, peak: Math.max(...pcm.map(Math.abs)) };
    });
    await expect.poll(async () => (await micStats()).packets).toBeGreaterThan(5);
    expect((await micStats()).peak).toBeLessThan(0.005);
    // Stop the only tone source before ready; anything heard later was captured early.
    await page.evaluate(() => (window as any).loopback.mic.stop());
    await page.waitForTimeout(150);
    expect((await micStats()).peak).toBeLessThan(0.005);
    const stage = talk.locator(".emulator-stage");
    const deviceState = stage.locator(".emulator-state");
    const header = page.locator(".companion-header [role=status]");
    await expect(stage).toHaveAttribute("data-state", "listening");
    await expect(deviceState).toHaveText("Live listening");
    await expect(header).toHaveText("You can start speaking");
    const geometry = () => Promise.all([header, deviceState, stage.locator(".emulator-face")].map(
      locator => locator.evaluate(el => {
        const { x, y, width, height } = el.getBoundingClientRect();
        return { x, y, width, height, whiteSpace: getComputedStyle(el).whiteSpace };
      }),
    ));
    const connecting = await geometry();
    expect(connecting.slice(0, 2).map(line => line.whiteSpace)).toEqual(["nowrap", "nowrap"]);
    send({ type: "realtime.ready" });
    await expect.poll(async () => (await micStats()).peak).toBeGreaterThan(0.025);
    await expect(deviceState).toHaveText("Live listening");
    await expect(header).toHaveText("Listening");
    await expect(stage).toHaveAttribute("data-state", "listening");
    expect(await geometry()).toEqual(connecting);
    const transcript = page.locator(".chat-card");
    await expect(deviceState).toHaveText("Live listening");
    send({ type: "transcript", text: "Stale Standard transcript" });
    send({ type: "realtime.transcript", role: "user", turn_id: "final-user", text: "Final Live user", final: true });
    await expect(transcript).toContainText("Final Live user");
    await expect(deviceState).toHaveText("Live listening");
    await expect(header).toHaveText("Listening");

    send({ type: "audio.start" });
    await expect(deviceState).toHaveText("Speaking");
    send({ type: "realtime.ready" });
    send({ type: "transcript", text: "Another Standard transcript" });
    send({ type: "realtime.transcript", role: "assistant", turn_id: "reply", text: "Live reply fragment" });
    await expect(transcript).toContainText("Live reply fragment");
    await expect(deviceState).toHaveText("Speaking");
    await expect(header).toHaveText("Speaking");
    send({ type: "audio.end", follow_up: true });
    await expect(deviceState).toHaveText("Listening for follow-up");
    send({ type: "audio.end", follow_up: false });
    await expect(deviceState).toHaveText("Standby · voice input paused");
    await talk.getByRole("button", { name: "Action: Wake device", exact: true }).click();
    await expect(deviceState).toHaveText("Live listening");
    for (let i = 0; i < 20; i++) socket.send(JSON.stringify({ type: "realtime.transcript", role: i % 2 ? "user" : "assistant", turn_id: `synthetic-${i % 2}`, text: `synthetic overlap ${i}` }));
    await expect.poll(async () => (await snapshot()).filter((e: any) => e.event === "inbound-rtp").length).toBeGreaterThanOrEqual(4);
    const entries = await snapshot();
    const inbound = entries.filter((e: any) => e.event === "inbound-rtp");
    expect(inbound.at(-1).packetsReceived).toBeGreaterThan(inbound[0].packetsReceived);
    expect(inbound.some((e: any) => e.audioLevel > 0)).toBe(true);
    const samples = entries.filter((e: any) => e.event === "sample");
    expect(samples.at(-1).currentTime).toBeGreaterThan(samples[0].currentTime);
    expect(entries.filter((e: any) => e.event === "play.request")).toHaveLength(1);
    expect(entries.some((e: any) => ["play.rejected", "playback.stalled", "playback.error"].includes(e.event))).toBe(false);
    console.log(`Loopback cycle ${cycle + 1}: packets ${inbound[0].packetsReceived}->${inbound.at(-1).packetsReceived}, lost=${inbound.at(-1).packetsLost}, jitter=${inbound.at(-1).jitter}, concealed=${inbound.at(-1).concealedSamples}`);
    await talk.getByRole("button", { name: "Action: Stop listening", exact: true }).click();
    const stopped = await snapshot();
    await page.waitForTimeout(1200);
    expect(await snapshot()).toEqual(stopped);
    await page.evaluate(async () => {
      for (const pc of (window as any).loopback.peers) pc.close();
      for (const ctx of (window as any).loopback.contexts) await ctx.close();
      (window as any).loopback.peers = []; (window as any).loopback.contexts = [];
    });
  }
});
