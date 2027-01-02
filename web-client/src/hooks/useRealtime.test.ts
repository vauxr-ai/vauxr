import { act, renderHook } from "@testing-library/react";
import { useRealtime } from "./useRealtime";

let graphs: FakeCapture[];
let autoInput: boolean;
class FakeCapture {
  track = { enabled: true, stop: vi.fn() };
  stream = { getTracks: () => [this.track], getAudioTracks: () => [this.track] };
  resume = vi.fn(async () => {});
  close = vi.fn(async () => {});
  audioWorklet = { addModule: vi.fn(async () => {}) };
  source = { connect: vi.fn((node: unknown) => {
    if (autoInput && this.workletOptions?.processorOptions?.reportInput)
      queueMicrotask(() => this.port.onmessage?.({ data: "input" }));
    return node;
  }), disconnect: vi.fn() };
  createMediaStreamSource = vi.fn(() => this.source);
  createMediaStreamDestination = () => ({ stream: this.stream });
  port!: { postMessage: ReturnType<typeof vi.fn>; close: ReturnType<typeof vi.fn>;
    onmessage?: (event: { data: unknown }) => void };
  workletOptions?: AudioWorkletNodeOptions;
  createGain = () => ({ gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() });
  constructor() { graphs.push(this); }
}
beforeEach(() => {
  graphs = [];
  autoInput = true;
  vi.stubGlobal("AudioContext", FakeCapture);
  vi.stubGlobal("AudioWorkletNode", class {
    connect = vi.fn((node: unknown) => node);
    disconnect = vi.fn();
    constructor(context: FakeCapture, _name: string, options: AudioWorkletNodeOptions) {
      context.workletOptions = options;
      context.port = { postMessage: vi.fn(), close: vi.fn() };
      Object.assign(this, { port: context.port });
    }
  });
  vi.stubGlobal("RTCPeerConnection", class extends EventTarget {
    close = vi.fn();
  });
  vi.stubGlobal("Audio", class extends EventTarget {
    pause = vi.fn();
  });
  vi.stubGlobal("navigator", { mediaDevices: {
    getUserMedia: () => new Promise(() => {}),
  } });
});
afterEach(() => vi.unstubAllGlobals());

function setup() {
  const send = vi.fn();
  const hook = renderHook(() => useRealtime(send));
  act(() => { void hook.result.current.start("browser", "token"); });
  const transcript = (turn_id: string, role: string, text: string, final = false) => {
    act(() => hook.result.current.control({ type: "realtime.transcript", turn_id, role, text, final }));
  };
  return { ...hook, send, transcript };
}

it("updates one turn for cumulative pieces and deduplicates final snapshots", () => {
  const { result, transcript } = setup();
  transcript("u1", "user", "Hel");
  transcript("u1", "user", "Hello world");
  transcript("u1", "user", "Hello world!", true);
  transcript("u1", "user", "Hello world!", true);
  transcript("u1", "user", "stale partial");
  transcript("a1", "assistant", "Hi");
  transcript("a1", "assistant", "Hi there.", true);
  expect(result.current.transcript).toBe(" You: Hello world! Agent: Hi there.");
});

it("keeps overlapping speakers separate and preserves interrupted text on stop", () => {
  const { result, send, transcript } = setup();
  transcript("a1", "assistant", "Let me");
  transcript("u1", "user", "Stop");
  transcript("a1", "assistant", "Let me check", true);
  transcript("u1", "user", "Stop that", true);
  transcript("u2", "user", "Another turn", true);
  transcript("a2", "assistant", "Partial reply");
  const expected = " Agent: Let me check You: Stop that You: Another turn Agent: Partial reply";
  expect(result.current.transcript).toBe(expected);
  act(() => result.current.stop());
  expect(send).toHaveBeenCalledWith({ type: "realtime.stop" });
  transcript("a2", "assistant", "late after stop", true);
  expect(result.current.transcript).toBe(expected);
  act(() => { void result.current.start("browser", "token"); });
  expect(result.current.transcript).toBe("");
  transcript("new-a1", "assistant", "Fresh", true);
  expect(result.current.transcript).toBe(" Agent: Fresh");
});

it("bounds display history and leaves standard transcript messages alone", () => {
  const { result, transcript } = setup();
  act(() => result.current.control({ type: "transcript", text: "standard mode" }));
  expect(result.current.transcript).toBe("");
  transcript("a1", "assistant", "x".repeat(7000));
  transcript("a1", "assistant", "x".repeat(7000), true);
  transcript("u1", "user", "Latest", true);
  expect(result.current.transcript.length).toBeLessThanOrEqual(6000);
  expect(result.current.transcript.endsWith(" You: Latest")).toBe(true);
});

it("ignores a rejected play and late track from a stopped session after restart", async () => {
  const peers: (EventTarget & { ontrack?: (e: { track: MediaStreamTrack }) => void })[] = [];
  let rejectPlay!: (error: Error) => void;
  const play = vi.fn(() => new Promise<void>((_, reject) => { rejectPlay = reject; }));
  vi.stubGlobal("RTCPeerConnection", class extends EventTarget {
    constructor() { super(); peers.push(this); }
    close = vi.fn(); addTrack = vi.fn(); createDataChannel = () => ({});
  });
  vi.stubGlobal("Audio", class extends EventTarget { pause = vi.fn(); play = play; });
  vi.stubGlobal("MediaStream", class {});
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } });
  const { result, send } = setup();
  await act(async () => {});
  const track = Object.assign(new EventTarget(), { kind: "audio", muted: false, readyState: "live" }) as MediaStreamTrack;
  act(() => peers[0].ontrack?.({ track }));
  expect(play).toHaveBeenCalledTimes(1);
  await act(async () => { void result.current.start("browser", "token"); });
  send.mockClear();
  await act(async () => { rejectPlay(new Error("old playback aborted")); });
  act(() => peers[0].ontrack?.({ track }));
  expect(play).toHaveBeenCalledTimes(1);
  expect(result.current.state).toBe("connecting");
  expect(result.current.error).toBe("");
  expect(send).not.toHaveBeenCalledWith({ type: "realtime.stop" });
});

function heartbeatSetup() {
  const channels: { readyState: string; send: ReturnType<typeof vi.fn>; onopen?: () => void }[] = [];
  const peers: { connectionState: string; onconnectionstatechange?: () => void }[] = [];
  vi.stubGlobal("RTCPeerConnection", class extends EventTarget {
    connectionState = "connected";
    constructor() { super(); peers.push(this); }
    close = vi.fn(); addTrack = vi.fn();
    createDataChannel = () => {
      const channel = { readyState: "open", send: vi.fn() };
      channels.push(channel);
      return channel;
    };
  });
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } });
  return { ...setup(), channels, peers };
}

describe("Pipecat data-channel heartbeat", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("keeps the actual hook below Pipecat 1.9's three-second write rejection gate", async () => {
    const { channels, unmount } = heartbeatSetup();
    await act(async () => {});
    const channel = channels[0];
    let lastPing = -Infinity;
    channel.send.mockImplementation((message: string) => {
      expect(message).toBe("ping");
      lastPing = Date.now();
    });
    act(() => channel.onopen?.());
    expect(lastPing).toBe(Date.now());
    // Cross several former five-second cycles, checking between timer ticks.
    for (let i = 0; i < 60; i++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(250); });
      expect(Date.now() - lastPing).toBeLessThan(3000);
    }
    unmount();
  });

  it.each(["stop", "unmount", "failed", "disconnected"])("ends heartbeats on %s", async (reason) => {
    const { channels, peers, result, unmount } = heartbeatSetup();
    await act(async () => {});
    const channel = channels[0];
    act(() => channel.onopen?.());
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    act(() => {
      if (reason === "unmount") unmount();
      else if (reason === "stop") result.current.stop();
      else { peers[0].connectionState = reason; peers[0].onconnectionstatechange?.(); }
    });
    channel.send.mockClear();
    // Late open callbacks must not resurrect a stopped attempt's interval.
    act(() => channel.onopen?.());
    await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
    expect(channel.send).not.toHaveBeenCalled();
  });

  it("does not send on a closed channel or let an old open replace the new timer", async () => {
    const { channels, result, unmount } = heartbeatSetup();
    await act(async () => {});
    act(() => channels[0].onopen?.());
    channels[0].readyState = "closed";
    channels[0].send.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(channels[0].send).not.toHaveBeenCalled();
    await act(async () => { void result.current.start("browser", "token"); });
    act(() => channels[1].onopen?.());
    channels[0].readyState = "open";
    act(() => channels[0].onopen?.());
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(channels[0].send).not.toHaveBeenCalled();
    expect(channels[1].send).toHaveBeenCalledTimes(3);
    act(() => result.current.stop());
    channels[1].send.mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(channels[1].send).not.toHaveBeenCalled();
    unmount();
  });
});

const followupId = "ac".repeat(16);
const followupControl = { type: "realtime.followup", request_id: followupId, path: "cold", expect_user: false };

function nativeSetup() {
  let allowPlay!: () => void;
  let denyPlay!: (error: Error) => void;
  const audio = Object.assign(new EventTarget(), {
    pause: vi.fn(),
    play: vi.fn(() => new Promise<void>((resolve, reject) => {
      allowPlay = resolve; denyPlay = reject;
    })),
    srcObject: null,
    volume: 1,
    muted: false,
  });
  const peers: Peer[] = [];
  class Peer extends EventTarget {
    constructor() { super(); peers.push(this); }
    connectionState = "connected";
    iceGatheringState = "complete";
    localDescription = { sdp: "test offer" };
    createOffer = vi.fn(async () => this.localDescription);
    setLocalDescription = vi.fn(async () => {});
    setRemoteDescription = vi.fn(async () => {});
    createDataChannel = () => ({});
    addTransceiver = vi.fn();
    addTrack = vi.fn();
    close = vi.fn();
    onconnectionstatechange?: () => void;
    ontrack?: (e: { track: MediaStreamTrack }) => void;
  }
  const fetchOffer = vi.fn(async (_url: string, _init: RequestInit) =>
    ({ ok: true, json: async () => ({ type: "answer", sdp: "test answer" }) }));
  const micTrack = { readyState: "live", stop: vi.fn() };
  const stream = { getTracks: () => [micTrack], getAudioTracks: () => [micTrack] };
  const getUserMedia = vi.fn(async () => stream);
  vi.stubGlobal("RTCPeerConnection", Peer);
  vi.stubGlobal("Audio", class { constructor() { return audio; } });
  vi.stubGlobal("MediaStream", class {});
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
  vi.stubGlobal("fetch", fetchOffer);
  const send = vi.fn();
  const { result } = renderHook(() => useRealtime(send));
  const followup = (message = followupControl, allowed = true) =>
    act(() => result.current.followup(message, "browser", "scoped-token", allowed));
  const control = (message: Parameters<typeof result.current.control>[0]) =>
    act(async () => result.current.control(message));
  const track = Object.assign(new EventTarget(), { kind: "audio", muted: false, readyState: "live" }) as MediaStreamTrack;
  const onTrack = () => act(() => peers[0].ontrack?.({ track }));
  return { result, followup, control, peers, send, getUserMedia, micTrack, stream, fetchOffer, onTrack, audio,
    senderReady: () => control({ type: "realtime.ready" }),
    playable: () => act(async () => allowPlay()),
    blocked: () => act(async () => denyPlay(new Error("Autoplay denied"))) };
}

it("correlates the cold arm and offer; waits for provider and real audio element playback before ready", async () => {
  const t = nativeSetup();
  act(() => t.result.current.volume(0.35, true));
  t.followup();
  const [start] = t.send.mock.calls[0];
  expect(start).toEqual({ type: "realtime.start", mode: "live",
    followup_request_id: followupId, startup_id: expect.any(Number) });
  expect(start.startup_id).toBeGreaterThan(0);
  expect(t.peers[0].addTransceiver).toHaveBeenCalledWith("audio", { direction: "recvonly" });
  expect(t.getUserMedia).not.toHaveBeenCalled();
  expect(t.fetchOffer).not.toHaveBeenCalled();
  await t.control({ type: "ready" });
  const [url, init] = t.fetchOffer.mock.calls[0];
  expect(url).toBe("/device/webrtc/offer");
  expect(init).toMatchObject({ credentials: "omit", headers: { Authorization: "Bearer scoped-token" } });
  expect(JSON.parse(init.body as string)).toMatchObject({ startup_id: start.startup_id, device_id: "browser" });

  t.onTrack();
  expect(t.audio.srcObject).not.toBeNull();
  expect(t.audio).toMatchObject({ volume: 0.35, muted: true });
  await t.control({ type: "realtime.ready" });
  expect(t.send).toHaveBeenCalledTimes(1);
  await t.playable();
  expect(t.send).toHaveBeenLastCalledWith({ type: "realtime.followup.ready", request_id: followupId });
  expect(t.result.current.receiveOnly).toBe(true);
  await t.control({ type: "audio.start", request_id: followupId });
  expect(t.result.current.state).toBe("playback");
  await t.control({ type: "audio.end", request_id: followupId });
  expect(t.result.current.state).toBe("standby");
  expect(t.getUserMedia).not.toHaveBeenCalled();
  const warmId = "be".repeat(16);
  t.followup({ ...followupControl, request_id: warmId, path: "warm" });
  expect(t.send).toHaveBeenLastCalledWith({ type: "realtime.followup.ready", request_id: warmId });
  expect(t.peers).toHaveLength(1);
  await t.control({ type: "realtime.followup.cancel", request_id: followupId });
  expect(t.peers[0].close).not.toHaveBeenCalled();
  await t.control({ type: "realtime.followup.cancel", request_id: warmId });
  expect(t.peers[0].close).toHaveBeenCalledOnce();
});

it("acknowledges warm wakes once while keeping the live microphone active", async () => {
  const t = nativeSetup();
  await act(async () => { void t.result.current.start("browser", "scoped-token"); });
  await t.control({ type: "realtime.armed" });
  await t.senderReady();
  t.onTrack();
  await t.playable();
  const warm = { ...followupControl, path: "warm" };
  t.followup(warm);
  t.followup(warm);
  expect(t.send.mock.calls.filter(([m]) => m.type === "realtime.followup.ready" && m.request_id === followupId)).toHaveLength(1);
  expect(t.result.current.state).toBe("listening");
  await t.control({ type: "audio.end", request_id: "other", follow_up: true });
  t.followup(warm);
  expect(t.send.mock.calls.filter(([m]) => m.type === "realtime.followup.ready" && m.request_id === followupId)).toHaveLength(1);
  await t.control({ type: "audio.end", request_id: followupId, follow_up: true });
  const next = "be".repeat(16);
  t.followup({ ...warm, request_id: next });
  expect(t.send).toHaveBeenLastCalledWith({ type: "realtime.followup.ready", request_id: next });
  expect(t.getUserMedia).toHaveBeenCalledOnce();
  expect(t.micTrack.stop).not.toHaveBeenCalled();
  expect(t.result.current.state).toBe("follow-up");
});

it("rejects policy, malformed wakes, unavailable warm peers, and autoplay failure", async () => {
  const t = nativeSetup();
  t.followup(followupControl, false);
  t.followup({ ...followupControl, expect_user: true });
  t.followup({ ...followupControl, path: "warm" });
  expect(t.send.mock.calls.map(([m]) => m)).toEqual(
    ["policy_disabled", "invalid_request", "peer_unavailable"].map(reason =>
      ({ type: "realtime.followup.rejected", request_id: followupId, reason })),
  );
  expect(t.peers).toHaveLength(0);
  t.followup();
  await t.control({ type: "ready" });
  t.onTrack();
  await t.blocked();
  expect(t.send).toHaveBeenCalledWith({ type: "realtime.followup.rejected", request_id: followupId, reason: "media_resume_failed" });
  expect(t.result.current.state).toBe("stopped");
  expect(t.audio.srcObject).toBeNull();
  expect(t.getUserMedia).not.toHaveBeenCalled();
});

it("bounds a pending cold wake and ignores its late playback completion", async () => {
  vi.useFakeTimers();
  try {
    const t = nativeSetup();
    t.followup();
    await t.control({ type: "ready" });
    t.onTrack();
    await act(async () => vi.advanceTimersByTimeAsync(14000));
    expect(t.send).toHaveBeenCalledWith({ type: "realtime.followup.rejected", request_id: followupId, reason: "startup_failed" });
    await t.playable();
    expect(t.send).not.toHaveBeenCalledWith({ type: "realtime.followup.ready", request_id: followupId });
    expect(t.result.current.state).toBe("stopped");
  } finally {
    vi.useRealTimers();
  }
});

async function readyReply() {
  const t = nativeSetup();
  t.followup();
  await t.control({ type: "ready" });
  t.onTrack();
  await t.playable();
  await t.control({ type: "realtime.ready" });
  await t.control({ type: "audio.start", request_id: followupId });
  return t;
}

const taggedEnd = { type: "audio.end", request_id: followupId, follow_up: true };

it("acquires permitted microphone once after the matching tagged playback ends", async () => {
  const t = await readyReply();
  expect(t.getUserMedia).not.toHaveBeenCalled();
  await t.control({ ...taggedEnd, request_id: "ff".repeat(16) });
  expect(t.getUserMedia).not.toHaveBeenCalled();
  await t.control(taggedEnd);
  await t.control(taggedEnd);
  expect(t.getUserMedia).toHaveBeenCalledOnce();
  expect(t.peers[0].close).toHaveBeenCalledOnce();
  expect(t.peers[1].addTrack).toHaveBeenCalledWith(graphs[0].track, graphs[0].stream);
  expect(t.send).toHaveBeenLastCalledWith({ type: "realtime.start", mode: "live" });
  await t.control({ type: "realtime.armed" });
  await t.senderReady();
  expect(t.result.current.state).toBe("listening");
  expect(t.result.current.receiveOnly).toBe(false);
});

it("keeps the receive-only peer in standby if microphone permission is denied", async () => {
  const t = await readyReply();
  t.getUserMedia.mockRejectedValueOnce(new DOMException("Denied", "NotAllowedError"));
  await t.control(taggedEnd);
  await t.control(taggedEnd);
  expect(t.getUserMedia).toHaveBeenCalledOnce();
  expect(t.result.current.state).toBe("standby");
  expect(t.result.current.receiveOnly).toBe(true);
  expect(t.peers).toHaveLength(1);
  expect(t.peers[0].close).not.toHaveBeenCalled();
});

it("discards a late permission grant after Stop without starting another peer", async () => {
  const t = await readyReply();
  let grant!: (stream: typeof t.stream) => void;
  t.getUserMedia.mockImplementationOnce(() => new Promise(resolve => { grant = resolve; }));
  await t.control(taggedEnd);
  await t.control(taggedEnd);
  expect(t.result.current.state).toBe("mic-permission");
  act(() => t.result.current.stop());
  await act(async () => grant(t.stream));
  expect(t.getUserMedia).toHaveBeenCalledOnce();
  expect(t.micTrack.stop).toHaveBeenCalledOnce();
  expect(t.peers).toHaveLength(1);
  expect(t.result.current.state).toBe("stopped");
});

it("returns to standby when the browser leaves the permission prompt unresolved", async () => {
  vi.useFakeTimers();
  try {
    const t = await readyReply();
    let grant!: (stream: typeof t.stream) => void;
    t.getUserMedia.mockImplementationOnce(() => new Promise(resolve => { grant = resolve; }));
    await t.control(taggedEnd);
    await act(async () => vi.advanceTimersByTimeAsync(15000));
    expect(t.result.current.state).toBe("standby");
    await act(async () => grant(t.stream));
    expect(t.micTrack.stop).toHaveBeenCalledOnce();
    expect(t.peers).toHaveLength(1);
    expect(t.peers[0].close).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});

it("pauses a warm sender, resumes the same peer and tapers it closed", async () => {
  vi.useFakeTimers();
  try {
    const t = nativeSetup();
    await act(async () => { void t.result.current.start("browser", "scoped-token"); });
    await t.control({ type: "realtime.armed" });
    await t.senderReady();
    t.onTrack();
    await t.playable();
    await t.control({ type: "audio.start" });
    expect(t.result.current.state).toBe("speaking");
    await t.control({ type: "audio.end", follow_up: false });
    expect(t.result.current.state).toBe("standby");
    expect(t.micTrack).toMatchObject({ enabled: false });
    expect(graphs[0].track.enabled).toBe(false);
    expect(graphs[0].source.disconnect).toHaveBeenCalledOnce();
    expect(graphs[0].port.postMessage).toHaveBeenLastCalledWith("pause");
    expect(t.send).toHaveBeenLastCalledWith({ type: "realtime.pause" });
    act(() => t.result.current.resume());
    expect(t.micTrack).toMatchObject({ enabled: true });
    expect(graphs[0].track.enabled).toBe(true);
    expect(graphs[0].port.postMessage).toHaveBeenLastCalledWith("release");
    expect(t.send).toHaveBeenLastCalledWith({ type: "realtime.resume" });
    expect(t.peers).toHaveLength(1);
    await t.control({ type: "audio.end", follow_up: true });
    expect(t.result.current.state).toBe("follow-up");
    expect(t.micTrack.enabled).toBe(true);
    await t.control({ type: "audio.end", follow_up: false });
    await act(async () => vi.advanceTimersByTimeAsync(179999));
    expect(t.result.current.state).toBe("standby");
    await act(async () => vi.advanceTimersByTimeAsync(1));
    expect(t.peers[0].close).toHaveBeenCalledOnce();
    expect(t.micTrack.stop).toHaveBeenCalledOnce();
    expect(t.result.current.state).toBe("stopped");
  } finally { vi.useRealTimers(); }
});

it("honors the configured standby window for a retained receive-only peer", async () => {
  vi.useFakeTimers();
  try {
    const t = await readyReply();
    act(() => t.result.current.setStandbyDuration(2500));
    await t.control({ ...taggedEnd, follow_up: false });
    expect(t.result.current.state).toBe("standby");
    expect(t.result.current.receiveOnly).toBe(true);
    expect(t.getUserMedia).not.toHaveBeenCalled();
    await act(async () => vi.advanceTimersByTimeAsync(2499));
    expect(t.peers[0].close).not.toHaveBeenCalled();
    await act(async () => vi.advanceTimersByTimeAsync(1));
    expect(t.peers[0].close).toHaveBeenCalledOnce();
    expect(t.result.current.state).toBe("stopped");
  } finally { vi.useRealTimers(); }
});

it("attaches capture before arming but releases only with negotiated, connected peer and server readiness", async () => {
  const t = nativeSetup();
  await act(async () => { void t.result.current.start("browser", "scoped-token"); });
  const graph = graphs[0];
  expect(t.getUserMedia).toHaveBeenCalledWith({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  expect(graph.createMediaStreamSource).toHaveBeenCalledWith(t.stream);
  expect(t.peers[0].addTrack).toHaveBeenCalledWith(graph.track, graph.stream);
  expect(t.fetchOffer).not.toHaveBeenCalled();
  expect(graph.port.postMessage).not.toHaveBeenCalled();

  const peer = t.peers[0];
  peer.connectionState = "connecting";
  let answer!: () => void;
  peer.setRemoteDescription.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  await t.control({ type: "realtime.armed" });
  await t.senderReady();
  expect(graph.port.postMessage).not.toHaveBeenCalled();
  await act(async () => answer());
  expect(graph.port.postMessage).not.toHaveBeenCalled();
  peer.connectionState = "connected";
  act(() => peer.onconnectionstatechange?.());
  expect(graph.port.postMessage).toHaveBeenCalledExactlyOnceWith("release");
  await t.senderReady();
  expect(graph.port.postMessage).toHaveBeenCalledTimes(1);
  act(() => t.result.current.stop());
});

it("discards stale readiness and peer callbacks when replacing a sender", async () => {
  const t = nativeSetup();
  await act(async () => { void t.result.current.start("browser", "scoped-token"); });
  let oldAnswer!: () => void;
  t.peers[0].setRemoteDescription.mockImplementationOnce(() => new Promise(resolve => { oldAnswer = resolve; }));
  await t.control({ type: "realtime.armed" });
  await t.senderReady();
  expect(graphs[0].port.postMessage).not.toHaveBeenCalled();

  await act(async () => { void t.result.current.start("browser", "scoped-token"); });
  expect(graphs[0].track.stop).toHaveBeenCalledOnce();
  expect(graphs[0].port.close).toHaveBeenCalledOnce();
  expect(graphs[0].close).toHaveBeenCalledOnce();
  await t.senderReady(); // An old control arriving before the replacement offers.
  t.peers[1].connectionState = "connecting";
  await t.control({ type: "realtime.armed" });
  expect(JSON.parse(t.fetchOffer.mock.calls[1][1].body as string)).toEqual({
    sdp: "test offer", type: "offer", device_id: "browser",
  });
  await act(async () => {
    oldAnswer();
    t.peers[0].onconnectionstatechange?.();
  });
  expect(graphs[1].port.postMessage).not.toHaveBeenCalled();
  t.peers[1].connectionState = "connected";
  act(() => t.peers[1].onconnectionstatechange?.());
  expect(graphs[1].port.postMessage).not.toHaveBeenCalled();
  await t.senderReady();
  expect(graphs[1].port.postMessage).toHaveBeenCalledExactlyOnceWith("release");
  act(() => t.result.current.stop());
  await t.senderReady();
  expect(graphs[1].port.postMessage).toHaveBeenCalledTimes(1);
  expect(graphs[1].track.stop).toHaveBeenCalledOnce();
});

it("stops a microphone grant received after cancellation without attaching it to the graph", async () => {
  const t = nativeSetup();
  let grant!: (stream: typeof t.stream) => void;
  t.getUserMedia.mockImplementationOnce(() => new Promise(resolve => { grant = resolve; }));
  await act(async () => { void t.result.current.start("browser", "scoped-token"); });
  act(() => t.result.current.stop());
  await act(async () => grant(t.stream));
  expect(t.micTrack.stop).toHaveBeenCalledOnce();
  expect(graphs[0].createMediaStreamSource).not.toHaveBeenCalled();
  expect(graphs[0].close).toHaveBeenCalledOnce();
  expect(t.fetchOffer).not.toHaveBeenCalled();
});

it("transfers only scalar ambient calibration into the Live worklet and stops its monitor", async () => {
  const t = nativeSetup();
  const ambientTrack = Object.assign(new EventTarget(), { stop: vi.fn() });
  const ambientStream = { getTracks: () => [ambientTrack], getAudioTracks: () => [ambientTrack] };
  t.getUserMedia.mockResolvedValueOnce(ambientStream as unknown as typeof t.stream);
  vi.stubGlobal("navigator", {
    permissions: { query: vi.fn(async () => ({ state: "granted" })) },
    mediaDevices: { getUserMedia: t.getUserMedia },
  });
  const report = vi.fn();
  const release = t.result.current.watchMic(report);
  const ambient = new AbortController();
  await act(async () => t.result.current.monitorMic(ambient.signal));
  expect(graphs[0].workletOptions?.processorOptions?.monitor).toBe(true);
  const onmessage = graphs[0].port.onmessage!;
  const sample = { micRms: 0.005, noiseFloorRms: 0.005, quietThreshold: 0.0125, prerollMs: 0, prerollState: "idle" };
  onmessage({ data: sample });
  expect(report).toHaveBeenLastCalledWith(sample);
  await act(async () => { void t.result.current.start("browser", "scoped-token"); });
  expect(ambientTrack.stop).toHaveBeenCalledOnce();
  expect(graphs[1].workletOptions?.processorOptions?.noiseFloorRms).toBe(0.005);
  onmessage({ data: { ...sample, noiseFloorRms: 0.009 } });
  expect(report).toHaveBeenLastCalledWith(undefined);
  release();
  act(() => t.result.current.stop());
  ambient.abort();
  expect(ambientTrack.stop).toHaveBeenCalledOnce();
});

it.each([
  ["pipeline", undefined],
  ["pipeline", "https://voice.example/custom/rtc/offer"],
  ["standard", undefined],
] as const)("arms %s with offer URL %s and releases unshortened RTP only when ready", async (mode, offerUrl) => {
  autoInput = false;
  const t = nativeSetup();
  await act(async () => { void t.result.current.start("browser", "scoped-token", mode, offerUrl); });
  const [start] = t.send.mock.calls[0];
  expect(start).toEqual({ type: "realtime.start", mode: "standard", startup_id: expect.any(Number) });
  const graph = graphs[0];
  expect(graph.workletOptions?.processorOptions?.quietSeconds).toBe(2.2);
  expect(t.peers[0].addTrack).toHaveBeenCalledWith(graph.track, graph.stream);
  expect(t.result.current.captureReady).toBe(false);
  expect(graph.port.postMessage).not.toHaveBeenCalled();
  await t.control({ type: "realtime.armed" });
  expect(t.fetchOffer).not.toHaveBeenCalled();
  await t.control({ type: "realtime.armed", startup_id: start.startup_id });
  expect(t.fetchOffer).toHaveBeenCalledOnce();
  const [url, init] = t.fetchOffer.mock.calls[0];
  expect(url).toBe(offerUrl ?? "/device/webrtc/offer");
  expect(init).toMatchObject({ credentials: "omit", headers: { Authorization: "Bearer scoped-token" } });
  expect(JSON.parse(init.body as string)).toMatchObject({ device_id: "browser", startup_id: start.startup_id });
  await act(async () => graph.port.onmessage?.({ data: "input" }));
  expect(t.result.current.captureReady).toBe(true);
  expect(t.result.current.state).toBe("connecting");
  expect(graph.port.postMessage).not.toHaveBeenCalled();
  await t.senderReady();
  expect(graph.port.postMessage).toHaveBeenCalledExactlyOnceWith("release");
  expect(t.result.current.state).toBe("listening");
  expect(t.audio.play).not.toHaveBeenCalled();
  await t.control({ type: "transcript", text: "How are you?" });
  expect(t.result.current.state).toBe("processing");
  await t.control({ type: "audio.start" });
  expect(t.result.current.state).toBe("speaking");
  await t.control({ type: "speech.start" });
  expect(t.result.current.state).toBe("listening");
  await t.control({ type: "audio.end", follow_up: true });
  expect(t.result.current.state).toBe("follow-up");
  await t.control({ type: "audio.end", follow_up: false });
  expect(t.micTrack).toMatchObject({ enabled: false });
  act(() => t.result.current.resume());
  expect(t.micTrack).toMatchObject({ enabled: true });
  expect(t.peers).toHaveLength(1);
  expect(graph.port.postMessage.mock.calls.map(([message]) => message)).toContain("pause");
  expect(graph.port.postMessage).toHaveBeenLastCalledWith("release");
  act(() => t.result.current.stop());
  expect(t.result.current.captureReady).toBe(false);
  expect(t.micTrack.stop).toHaveBeenCalledOnce();
});

it("tracks voice.status waking state, clears on ready, and cancels cleanly on stop", () => {
  const { result, send } = setup();
  expect(result.current.waking).toBe(false);
  act(() =>
    result.current.control({
      type: "voice.status",
      status: "waking",
      reason: "voice_engine_waking",
      message: "Waking voice engine...",
      retry_after: 5,
    }),
  );
  expect(result.current.waking).toBe(true);
  expect(result.current.wakingMessage).toBe("Waking voice engine...");
  expect(result.current.error).toBe("");

  act(() =>
    result.current.control({
      type: "voice.status",
      status: "ready",
      reason: "voice_engine_waking",
    }),
  );
  expect(result.current.waking).toBe(false);

  act(() =>
    result.current.control({
      type: "voice.status",
      status: "waking",
      reason: "voice_engine_waking",
      message: "Waking voice engine...",
      retry_after: 5,
    }),
  );
  expect(result.current.waking).toBe(true);
  act(() => result.current.stop());
  expect(result.current.waking).toBe(false);
  expect(result.current.state).toBe("stopped");
  expect(send).toHaveBeenCalledWith({ type: "realtime.stop" });
});

it("clears the 45s waking timer when voice.status ready arrives so listening does not time out", async () => {
  vi.useFakeTimers();
  try {
    const t = nativeSetup();
    await act(async () => { void t.result.current.start("browser", "scoped-token", "pipeline"); });
    const [start] = t.send.mock.calls[0];
    await t.control({ type: "realtime.armed", startup_id: start.startup_id });
    await t.senderReady();
    expect(t.result.current.state).toBe("listening");

    await t.control({ type: "voice.status", status: "waking", reason: "voice_engine_waking", retry_after: 5 });
    expect(t.result.current.waking).toBe(true);
    await t.control({ type: "voice.status", status: "ready" });
    expect(t.result.current.waking).toBe(false);

    await act(async () => { vi.advanceTimersByTime(60_000); });
    expect(t.result.current.state).toBe("listening");
    expect(t.result.current.error).toBe("");
    act(() => t.result.current.stop());
  } finally {
    vi.useRealTimers();
  }
});

it("mutes and unmutes an active follow-up session without orphaning the WebRTC sender track", async () => {
  const t = nativeSetup();
  await act(async () => { void t.result.current.start("browser", "scoped-token", "pipeline"); });
  const [start] = t.send.mock.calls[0];
  const graph = graphs[0];
  await t.control({ type: "realtime.armed", startup_id: start.startup_id });
  await t.senderReady();
  await t.control({ type: "audio.end", follow_up: true });
  expect(t.result.current.state).toBe("follow-up");

  // Mute in follow-up: disables mic + sender track and pauses preroll without disconnecting.
  act(() => { t.result.current.setMicMuted(true); });
  expect(t.result.current.state).toBe("follow-up");
  expect(t.micTrack.enabled).toBe(false);
  expect(graph.track.enabled).toBe(false);
  expect(graph.port.postMessage).toHaveBeenLastCalledWith("pause");

  // Unmute: re-enables the SAME sender track attached to pc.addTrack and releases preroll.
  act(() => { t.result.current.setMicMuted(false); });
  expect(t.result.current.state).toBe("follow-up");
  expect(t.micTrack.enabled).toBe(true);
  expect(graph.track.enabled).toBe(true);
  expect(graph.port.postMessage).toHaveBeenLastCalledWith("release");
  expect(t.peers).toHaveLength(1);
});

it("gates outbound mic while waking and re-enables capture automatically on ready without disconnecting", async () => {
  const t = nativeSetup();
  await act(async () => { void t.result.current.start("browser", "scoped-token", "pipeline"); });
  const [start] = t.send.mock.calls[0];
  const graph = graphs[0];
  await t.control({ type: "realtime.armed", startup_id: start.startup_id });
  await t.senderReady();
  expect(t.result.current.state).toBe("listening");

  // Entering waking pauses outbound mic + sender track without tearing down WebRTC.
  await t.control({ type: "voice.status", status: "waking", reason: "voice_engine_waking", retry_after: 5 });
  expect(t.result.current.waking).toBe(true);
  expect(t.micTrack.enabled).toBe(false);
  expect(graph.track.enabled).toBe(false);
  expect(graph.port.postMessage).toHaveBeenLastCalledWith("pause");
  expect(t.peers).toHaveLength(1);

  // Ready resumes outbound mic + sender track automatically.
  await t.control({ type: "voice.status", status: "ready" });
  expect(t.result.current.waking).toBe(false);
  expect(t.micTrack.enabled).toBe(true);
  expect(graph.track.enabled).toBe(true);
  expect(graph.port.postMessage).toHaveBeenLastCalledWith("release");
  expect(t.peers).toHaveLength(1);
});
