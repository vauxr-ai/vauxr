import { VauxrClient, VauxrState } from "@vauxr/client";
import { localWakeWord } from "./hooks/localWakeWord";
import "./hooks/realtimeDiagnostics";
import { ABORT_MESSAGE } from "./hooks/voiceProtocol";
import { ownerFetch } from "./auth/api";
import { SpeechSegmenter } from "./hooks/speechSegmenter";
import { useRealtime } from "./hooks/useRealtime";
import OwnerGate from "./auth/OwnerGate";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Layout from "./components/Layout";
import Sidebar, { type SectionId } from "./components/Sidebar";
import TalkPanel, { type TalkMode } from "./components/TalkPanel";
import { AppearanceProvider } from "./components/Appearance";
import CompanionControls from "./components/CompanionControls";
import Companion from "./components/Companion";
import { companionStatus } from "./hooks/companionStatus";
import { useActiveRoute } from "./hooks/useActiveRoute";
import StatusBar from "./components/StatusBar";
import EventLog from "./components/EventLog";
import ConfigPanel from "./components/ConfigPanel";
import AgentsPanel from "./components/AgentsPanel";
import AddAgent from "./components/AddAgent";
import DevicesPanel from "./components/DevicesPanel";
import SettingsPanel from "./components/SettingsPanel";
import { useWebSocket } from "./hooks/useWebSocket";
import { browserAudio, useAudio } from "./hooks/useAudio";

const CONNECTED_STATES = [
  "connected",
  "listening",
  "processing",
  "speaking",
] as const;

export default function App() {
  return (
    <AppearanceProvider>
      <OwnerGate>
        <OwnerApp />
      </OwnerGate>
    </AppearanceProvider>
  );
}

function OwnerApp() {
  const [agentsRefreshVersion, setAgentsRefreshVersion] = useState(0);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [activeSection, setActiveSection] = useState<SectionId>("agents");
  const [companionOpen, setCompanionOpen] = useState(false);
  const [viewContext, setViewContext] = useState("Agents");
  const activeRoute = useActiveRoute();
  const browserCredential = useCallback(() => credential.current, []);
  const [powerRequested, setPowerRequested] = useState(false);
  const [enrollingBrowser, setEnrollingBrowser] = useState(false);
  useEffect(() => {
    setViewContext(
      activeSection === "devices"
        ? "Devices"
        : activeSection === "settings"
          ? "Settings"
          : "Agents",
    );
  }, [activeSection]);
  const [connectionEpoch, setConnectionEpoch] = useState(0);
  const [modeLoaded, setModeLoaded] = useState(false);
  const [modeBusy, setModeBusy] = useState(false);
  const [modeError, setModeError] = useState("");
  const [voiceConflict, setVoiceConflict] = useState("");
  const [chatOnly, setChatOnly] = useState(false);
  const [availableVoiceModes, setAvailableVoiceModes] = useState([
    "standard",
    "realtime",
  ]);
  const [deviceRoute, setDeviceRoute] = useState("");
  const modeRequest = useRef(0);
  const segmenter = useRef(new SpeechSegmenter());
  const acceptPlayback = useRef(false);
  const acceptPush = useRef(false);
  const awaitingReady = useRef(false);
  const responseExpected = useRef(false);
  const credential = useRef("");
  const [transcript, setTranscript] = useState("");
  const [talking, setTalking] = useState(false);
  const [followUpListening, setFollowUpListening] = useState(false);
  const talkingRef = useRef(false);
  const captureReadyRef = useRef(false);
  const captureGeneration = useRef(0);
  const replyTimer = useRef<ReturnType<typeof setTimeout>>();
  const followUpTimer = useRef<ReturnType<typeof setTimeout>>();
  const clearVoiceTimers = () => {
    clearTimeout(replyTimer.current);
    clearTimeout(followUpTimer.current);
  };
  const stopCapture = () => {
    captureGeneration.current++;
    captureReadyRef.current = false;
    talkingRef.current = false;
    segmenter.current.reset();
    setTalking(false);
    setFollowUpListening(false);
    audio.stopCapture();
  };
  const [wsUrl, setWsUrl] = useState("");

  const [deviceId, setDeviceId] = useState("");

  const [talkMode, setTalkMode] = useState<TalkMode>("toggle");
  const talkModeRef = useRef(talkMode);
  talkModeRef.current = talkMode;
  const [micMuted, setMicMuted] = useState(false);
  const micMutedRef = useRef(false);
  const [wakeStatus, setWakeStatus] = useState("");
  const [wakeArmed, setWakeArmed] = useState(false);
  const [inputLevel, setInputLevel] = useState(0);
  const [outputVolume, setOutputVolumeState] = useState(0.85);
  const [outputMuted, setOutputMutedState] = useState(false);
  const mutedRef = useRef(false);
  const [latencyMs, setLatencyMs] = useState<number | null>(null);

  // Round-trip latency: voice.end → first audio frame back from server.
  const pendingLatencyStart = useRef<number | null>(null);

  const wsOpts = useMemo(
    () => ({
      onReady: () => {},
      onPushAudio: (_pcm: ArrayBuffer, _rate: number) => {},
      onControl: (_message: Parameters<ReturnType<typeof useRealtime>["control"]>[0]) => {},
      onTranscript: (text: string) => setTranscript(text),
      onAudioStart: (sampleRate: number) => {
        audio.setPlaybackRate(sampleRate);
      },
      onAudioFrame: (pcm: ArrayBuffer) => {
        if (pendingLatencyStart.current != null) {
          setLatencyMs(
            Math.round(performance.now() - pendingLatencyStart.current),
          );
          pendingLatencyStart.current = null;
        }
        ws.setState("speaking");
        audio.queuePlayback(pcm);
      },
      onAudioEnd: (followUp: boolean) => {
        audio.resetPlayback();
        setFollowUpListening(followUp);
      },
      onError: (_code: string, _message: string) => {},
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const [client] = useState(() => new VauxrClient({
    audio: browserAudio(),
    wakeWord: localWakeWord(),
    transportEvents: wsOpts,
  }));
  const ws = useWebSocket(wsOpts, client.socket);
  const realtime = useRealtime(ws.sendJson, client.realtime);
  const audio = useAudio({
    onPcmChunk: useCallback(
      (pcm: Int16Array) => {
        if (micMutedRef.current || !talkingRef.current || !captureReadyRef.current) return;
        if (talkMode === "toggle") {
          segmenter.current.push(
            pcm,
            () => {
              clearVoiceTimers();
              setFollowUpListening(false);
              acceptPlayback.current = false;
              audio.stopPlayback();
              ws.sendJson(ABORT_MESSAGE);
              awaitingReady.current = true;
              responseExpected.current = false;
              ws.sendVoiceStart();
              ws.setState("listening");
            },
            ws.sendAudioFrame,
            () => {
              responseExpected.current = true;
              ws.sendJson({ type: "voice.end" });
              ws.setState("processing");
              pendingLatencyStart.current = performance.now();
            },
          );
        } else ws.sendAudioFrame(pcm);
      },
      [ws, talkMode],
    ),
    onInputLevel: useCallback((level: number) => {
      setInputLevel(level);
    }, []),
  }, client.audio);

  useEffect(() => {
    const stop = () => {
      clearVoiceTimers();
      responseExpected.current = false;
      segmenter.current.reset();
      acceptPlayback.current = false;
      acceptPush.current = false;
      captureGeneration.current++;
      captureReadyRef.current = false;
      talkingRef.current = false;
      setTalking(false);
      audio.stopCapture();
      audio.stopPlayback();
      realtime.stop();
      client.disconnect();
    };
    window.addEventListener("voice-stop", stop);
    return () => {
      window.removeEventListener("voice-stop", stop);
      stop();
    };
  }, []);
  useEffect(() => {
    if (ws.state === "disconnected") {
      clearVoiceTimers();
      realtime.stop();
      responseExpected.current = false;
      segmenter.current.reset();
      acceptPlayback.current = false;
      acceptPush.current = false;
      captureGeneration.current++;
      captureReadyRef.current = false;
      talkingRef.current = false;
      setTalking(false);
      audio.stopCapture();
      audio.stopPlayback();
    }
  }, [ws.state]);

  // Patch the memoized opts to use live refs
  wsOpts.onControl = (message) => {
    if (message.type === "realtime.followup") {
      realtime.followup(message, deviceId, credential.current, talkMode === "realtime" && !micMutedRef.current &&
        modeLoaded && !modeBusy && !chatOnly && !voiceConflict && availableVoiceModes.includes("realtime"));
    } else if (message.type === "device.control") {
      const volume = message.params?.volume;
      if (message.command === "mute") setMuted(true);
      else if (message.command === "unmute") setMuted(false);
      else if (message.command === "set_volume" && typeof volume === "number" &&
          Number.isInteger(volume) && volume >= 0 && volume <= 100) {
        setVolume(volume / 100);
      }
    } else {
      const wasLiveProcessing = client.realtime.state === "processing";
      realtime.control(message);
      if (wasLiveProcessing && message.type === "audio.end" && message.follow_up === false &&
          ["warm-quiet"].includes(client.realtime.state) && playbackEnabled.current) audio.cue("goodbye");
    }
  };
  wsOpts.onReady = () => {
    awaitingReady.current = false;
    if (captureReadyRef.current && talkingRef.current) ws.setState("listening");
  };
  wsOpts.onError = (_code: string, message: string) => {
    // Failed Standard turns cannot retain capture or accept a late response.
    // Realtime owns its own error teardown through onControl.
    if (talkMode !== "realtime") stopVoice();
    setModeError(message);
  };
  wsOpts.onAudioStart = (rate: number) => {
    if (!responseExpected.current || awaitingReady.current) return;
    // A response can only begin after our utterance has ended. Ignore late
    // response frames while recording the replacement utterance.
    if (
      captureReadyRef.current &&
      (talkMode === "hold" || segmenter.current.active)
    )
      return;
    acceptPlayback.current = true;
    audio.setPlaybackRate(rate);
  };
  wsOpts.onAudioFrame = (pcm: ArrayBuffer) => {
    if (!acceptPlayback.current) return;
    if (pendingLatencyStart.current != null) {
      setLatencyMs(Math.round(performance.now() - pendingLatencyStart.current));
      pendingLatencyStart.current = null;
    }
    ws.setState("speaking");
    audio.queuePlayback(pcm);
  };
  wsOpts.onPushAudio = (pcm, rate) => {
    // Push audio is a separate wire frame; it must not open the turn-response gate.
    if (chatOnly || talkingRef.current || responseExpected.current || realtime.state !== "stopped") return;
    acceptPush.current = true;
    audio.setPlaybackRate(rate);
    audio.queuePlayback(pcm);
    ws.setState("speaking");
  };
  wsOpts.onAudioEnd = (followUp: boolean) => {
    const pushed = acceptPush.current;
    if (!pushed && !acceptPlayback.current) {
      if (responseExpected.current && !awaitingReady.current && !followUp) {
        responseExpected.current = false;
        pendingLatencyStart.current = null;
        if (playbackEnabled.current) audio.cue("goodbye");
        stopCapture();
      }
      return;
    }
    responseExpected.current = false;
    acceptPlayback.current = false;
    const emptyReply = !pushed && pendingLatencyStart.current !== null;
    const finish = () => {
      acceptPush.current = false;
      audio.resetPlayback();
      ws.setState("connected");
      if (pushed) return;
      if (emptyReply && !followUp) {
        pendingLatencyStart.current = null;
        if (playbackEnabled.current) audio.cue("goodbye");
      }
      if (talkMode === "toggle" && !followUp) {
        stopCapture();
        return;
      }
      setFollowUpListening(followUp);
      if (followUp && talkMode === "toggle") {
        // Follow-up is an opportunity, not permission to retain the mic forever.
        followUpTimer.current = setTimeout(() => {
          stopCapture();
          if (playbackEnabled.current) audio.cue("goodbye");
        }, 12000);
      }
    };
    const queued = audio.playbackRemainingMs?.() ?? 0;
    if (queued > 0) {
      // audio.end is a wire boundary; Action remains Stop reply until the
      // browser audio queue has drained (or the user barges in).
      ws.setState("speaking");
      replyTimer.current = setTimeout(finish, queued);
    } else finish();
  };

  const handleConnect = useCallback(
    (url: string, dev: string, token: string) => {
      credential.current = token;
      setModeLoaded(false);
      setDeviceRoute("");
      setConnectionEpoch((epoch) => epoch + 1);
      setWsUrl(url);

      setDeviceId(dev);
      client.connect(url, dev, token);
    },
    [client],
  );

  const stopVoice = useCallback(() => {
    clearVoiceTimers();
    client.disarmWake();
    captureGeneration.current++;
    captureReadyRef.current = false;
    talkingRef.current = false;
    segmenter.current.reset();
    acceptPlayback.current = false;
    acceptPush.current = false;
    responseExpected.current = false;
    setTalking(false);
    setInputLevel(0);
    pendingLatencyStart.current = null;
    setFollowUpListening(false);
    audio.stopCapture();
    audio.stopPlayback();
    realtime.stop();
    ws.sendJson(ABORT_MESSAGE);
    if (ws.state !== "disconnected") ws.setState("connected");
  }, [audio, client, realtime, ws]);

  const stopVoiceRef = useRef(stopVoice);
  stopVoiceRef.current = stopVoice;

  useEffect(() => {
    if (!deviceId) return;
    const controller = new AbortController();
    const refresh = async (event?: Event) => {
      const detail = (event as CustomEvent | undefined)?.detail;
      if (
        event &&
        event.type !== "agent-route-changed" &&
        (detail?.source === "talk" ||
          (detail?.scope !== "global" && detail?.deviceId !== deviceId))
      )
        return;
      const attempt = ++modeRequest.current;
      if (!event) setModeBusy(true);
      try {
        const response = await ownerFetch(
          `/api/devices/${encodeURIComponent(deviceId)}/speech`,
          { signal: controller.signal },
        );
        if (!response.ok) throw new Error("Unable to load device voice mode");
        const data = await response.json();
        if (attempt !== modeRequest.current || controller.signal.aborted)
          return;
        const policy = data.policy;
        setChatOnly(policy?.chat_only === true);
        if (policy?.chat_only) stopVoiceRef.current();
        setAvailableVoiceModes(
          policy?.assigned || policy?.configured
            ? policy.available_modes
            : ["standard", "realtime"],
        );
        setVoiceConflict(policy?.conflict || "");
        setDeviceRoute(
          policy?.agents?.find(
            (agent: { id: string; name: string }) =>
              agent.id === policy.agent_id,
          )?.name || (policy?.assigned ? "Assigned agent unavailable" : ""),
        );
        if (policy?.conflict) stopVoiceRef.current();
        const current = talkModeRef.current;
        const standard =
          event && current !== "realtime"
            ? current
            : localStorage.getItem(`vauxr-talk-${deviceId}`) === "hold"
              ? "hold"
              : "toggle";
        const next = data.voice?.mode === "realtime" ? "realtime" : standard;
        if (!policy?.chat_only && next !== current) {
          stopVoiceRef.current();
          setTalkMode(next);
        }
        setModeLoaded(true);
        setModeError("");
      } catch (error) {
        if (!controller.signal.aborted) setModeError(String(error));
      } finally {
        if (attempt === modeRequest.current && !controller.signal.aborted)
          setModeBusy(false);
      }
    };
    void refresh();
    window.addEventListener("speech-settings-changed", refresh);
    window.addEventListener("agent-route-changed", refresh);
    return () => {
      controller.abort();
      modeRequest.current++;
      window.removeEventListener("speech-settings-changed", refresh);
      window.removeEventListener("agent-route-changed", refresh);
    };
  }, [deviceId, connectionEpoch]);

  const changeMode = async (next: TalkMode) => {
    if (chatOnly || modeBusy || next === talkMode) return;
    stopVoice();
    setModeBusy(true);
    setModeError("");
    const attempt = ++modeRequest.current;
    try {
      const response = await ownerFetch(
        `/api/devices/${encodeURIComponent(deviceId)}/speech`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            mode: next === "realtime" ? "realtime" : "standard",
          }),
        },
      );
      if (!response.ok) {
        const failure = await response.json();
        throw new Error(failure.error || "Unable to save voice mode");
      }
      if (attempt !== modeRequest.current) return;
      setVoiceConflict("");
      setTalkMode(next);
      setModeLoaded(true);
      if (next !== "realtime")
        localStorage.setItem(`vauxr-talk-${deviceId}`, next);
      window.dispatchEvent(
        new CustomEvent("speech-settings-changed", {
          detail: { source: "talk", deviceId },
        }),
      );
    } catch (error) {
      if (attempt === modeRequest.current) setModeError(String(error));
    } finally {
      if (attempt === modeRequest.current) setModeBusy(false);
    }
  };


  const startActualTalking = useCallback(async () => {
    if (talkingRef.current) return;
    clearVoiceTimers();
    const attempt = ++captureGeneration.current;
    talkingRef.current = true;
    captureReadyRef.current = false;
    setTalking(true);
    setFollowUpListening(false);
    setModeError("");
    try {
      if (!navigator.mediaDevices?.getUserMedia) {
        throw new Error(
          "mic unavailable: page must be served over HTTPS or localhost (insecure context)",
        );
      }
      await audio.startCapture();
      if (attempt !== captureGeneration.current) return;
      captureReadyRef.current = true;
      if (talkMode === "hold") {
        acceptPlayback.current = false;
        audio.stopPlayback();
        awaitingReady.current = true;
        responseExpected.current = false;
        ws.sendVoiceStart();
      }
      ws.setState("listening");
    } catch (err) {
      if (attempt !== captureGeneration.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      setModeError(`Microphone capture failed: ${msg}`);
      ws.addLog("sys", `Microphone capture failed: ${msg}`);
      audio.stopCapture();
      responseExpected.current = false;
      segmenter.current.reset();
      acceptPlayback.current = false;
      acceptPush.current = false;
      captureGeneration.current++;
      captureReadyRef.current = false;
      talkingRef.current = false;
      setTalking(false);
      ws.setState("connected");
    }
  }, [ws, audio, talkMode]);

  const stopActualTalking = useCallback(() => {
    if (!talkingRef.current) return;
    captureGeneration.current++;
    talkingRef.current = false;
    setTalking(false);
    audio.stopCapture();
    if (!captureReadyRef.current) return;
    captureReadyRef.current = false;
    responseExpected.current = true;
    ws.sendJson({ type: "voice.end" });
    ws.setState("processing");
    pendingLatencyStart.current = performance.now();
  }, [ws, audio]);

  const handleTalkStart = useCallback(async () => {
    if (micMutedRef.current || chatOnly || !availableVoiceModes.includes(talkMode === "realtime" ? "realtime" : "standard")
      || voiceConflict || modeBusy || (deviceId && !modeLoaded)) return;
    client.disarmWake();
    if (talkMode === "realtime") {
      if (realtime.state === "warm-quiet") realtime.resume();
      else if (realtime.state === "stopped" || realtime.state === "standby")
        await realtime.start(deviceId, credential.current);
      else stopVoice();
      return;
    }
    if (talkMode === "toggle") {
      if (talkingRef.current) stopVoice();
      else await startActualTalking();
      return;
    }
    await startActualTalking();
  }, [
    talkMode,
    client,
    startActualTalking,
    stopVoice,
    realtime,
    deviceId,
    voiceConflict,
    modeBusy,
    modeLoaded,
    chatOnly,
    availableVoiceModes,
  ]);

  const handleTalkEnd = useCallback(() => {
    if (talkMode !== "hold") return;
    stopActualTalking();
  }, [talkMode, stopActualTalking]);

  const handleInterrupt = useCallback(() => {
    clearVoiceTimers();
    responseExpected.current = false;
    acceptPlayback.current = false;
    acceptPush.current = false;
    audio.stopPlayback();
    ws.sendJson(ABORT_MESSAGE);
    ws.setState("connected");
    ws.addLog("sys", "Playback interrupted");
  }, [audio, ws]);

  const setMuted = useCallback((muted: boolean) => {
    mutedRef.current = muted;
    setOutputMutedState(muted);
    client.setVolume(outputVolume * 100, muted);
  }, [client, outputVolume]);
  const setVolume = useCallback((value: number) => {
    setOutputVolumeState(value);
    client.setVolume(value * 100, mutedRef.current);
  }, [client]);

  const handleSetVolume = useCallback(
    (value: number) => {
      if (mutedRef.current && value > 0) setMuted(false);
      setVolume(value);
    },
    [setMuted, setVolume],
  );

  const handleToggleMute = useCallback(() => setMuted(!mutedRef.current), [setMuted]);

  const isConnected = (CONNECTED_STATES as readonly string[]).includes(
    ws.state,
  );
  const [booted, setBooted] = useState(false);
  const playbackEnabled = useRef(false);
  useEffect(() => {
    if (!isConnected) { setBooted(false); return; }
    if (playbackEnabled.current) audio.cue("boot");
    setBooted(true);
  }, [isConnected, audio]);
  const handleMicMute = () => {
    const muted = !micMutedRef.current;
    micMutedRef.current = muted; // Block callbacks before React commits the new UI.
    setMicMuted(muted);
    if (muted) stopVoice();
  };
  const handleAction = () => {
    if (ws.state === "processing" || ws.state === "speaking" ||
        (realtime.state !== "stopped" && realtime.state !== "warm-quiet" && realtime.state !== "standby") ||
        talkingRef.current || followUpListening || acceptPush.current) {
      stopVoice();
      if (typeof AudioContext === "function") { audio.preparePlayback(); audio.cue("stop"); }
      return;
    }
    if (typeof AudioContext === "function") { audio.preparePlayback(); audio.cue("wake"); }
    void handleTalkStart();
  };
  const wakeAction = useRef(handleAction);
  wakeAction.current = handleAction;
  const canArmWake = isConnected && modeLoaded && !modeBusy && !chatOnly && !voiceConflict &&
    !micMuted && ws.state === "connected" && !talking && !followUpListening &&
    (realtime.state === "stopped" || realtime.state === "standby" || realtime.state === "warm-quiet");
  useEffect(() => {
    setWakeStatus("");
    setWakeArmed(false);
    if (!canArmWake || talkMode === "hold") return;
    let current = true;
    void client.armWake(() => wakeAction.current(), error => { if (current) { setWakeArmed(false); setWakeStatus(error.message); } }).then(
      () => { if (current) {
        setWakeArmed(true);
        setWakeStatus("On-device wake word ready · Say Hey Nova");
      } },
      error => { if (current) setWakeStatus(error instanceof Error ? error.message : "Wake word unavailable. Use Action."); },
    );
    return () => { current = false; client.disarmWake(); };
  }, [canArmWake, talkMode, client]);

  const micUnavailable =
    typeof window !== "undefined" &&
    (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia);

  // These are observed browser states, not capability claims for physical devices.
  const capturing =
    talking ||
    followUpListening ||
    (talkMode === "realtime" && !["stopped", "warm-quiet", "standby"].includes(realtime.state) && !realtime.receiveOnly);
  const voiceStatus = companionStatus({
    connected: isConnected,
    capturing,
    enrolling: enrollingBrowser,
    state: ws.state,
    realtime: talkMode !== "realtime" ? "stopped" :
      realtime.state === "mic-permission" ? "connecting" : realtime.state,
    error: ws.connectionError,
    outputMuted,
    wakeArmed: wakeArmed && canArmWake,
  });
  const pageTitle =
    activeSection === "devices"
      ? "Devices"
      : activeSection === "settings"
        ? "Settings"
        : "Agents";
  const pageDescription =
    activeSection === "devices"
      ? "Manage connected devices and their voice configuration."
      : activeSection === "settings"
        ? "Voice defaults, actions and owner access."
        : "Manage the routes that connect your devices to an agent.";

  return (
    <Layout
      sidebar={
        <Sidebar
          active={activeSection}
          onSelect={(section) => {
            if (section !== activeSection && settingsDirty && !window.confirm("Discard unsaved Settings edits?")) return;
            setActiveSection(section);
          }}
          connectionState={ws.state}
          deviceId={deviceId}
        />
      }
      expanded={companionOpen}
      main={
        <div className="resource-page">
          <header className="page-heading">
            <p className="eyebrow">Workspace</p>
            <div className="page-title-row">
              <h1>{pageTitle}</h1>
              {activeSection === "agents" && <div className="agents-toolbar"><AddAgent onCreated={async () => { setAgentsRefreshVersion(value => value + 1); }} /></div>}
            </div>
            <p>{pageDescription}</p>
          </header>
          {activeSection === "devices" ? (
            <DevicesPanel browserDeviceId={deviceId} browserConnected={isConnected} browserCredential={browserCredential}
              wsUrl={wsUrl}
              token=""
              wsState="connected"
              addLog={ws.addLog}
              onContext={setViewContext}
              logs={ws.log}
            />
          ) : activeSection === "settings" ? (
            <>
              <SettingsPanel
                onDirtyChange={setSettingsDirty}
                wsUrl={wsUrl}
                token=""
                wsState="connected"
                addLog={ws.addLog}
              />
            </>
          ) : (
            <AgentsPanel refreshVersion={agentsRefreshVersion} onContext={setViewContext} browserDeviceId={deviceId} browserConnected={isConnected} browserCredential={browserCredential} />
          )}

        </div>
      }
      talk={
        <Companion
          chatOnly={chatOnly}
          open={companionOpen}
          onOpen={setCompanionOpen}
          context={viewContext}
          route={deviceRoute || activeRoute}
          state={chatOnly ? "Chat-only · Voice unavailable" : voiceStatus}
          connection={powerSlot => (
            <ConfigPanel
              powerSlot={powerSlot}
              compact={!companionOpen}
              chatOnly={chatOnly}
              connected={isConnected}
              connecting={enrollingBrowser || ws.state === "connecting"}
              onEnrollmentChange={setEnrollingBrowser}
              onPowerChange={setPowerRequested}
              onConnect={(url, id, token) => {
                handleConnect(url, id, token);
                setCompanionOpen(true);
              }}
              onPowerOn={() => {
                playbackEnabled.current = typeof AudioContext === "function";
                if (playbackEnabled.current) audio.preparePlayback();
              }}
              onDisconnect={() => client.disconnect()}
            />
          )}
        >
          <CompanionControls browserId={deviceId} credential={browserCredential}
            epoch={connectionEpoch}
            onSwitch={stopVoice} />
          {micUnavailable && !chatOnly && <MicWarning />}
          {(voiceConflict ||
            modeError ||
            realtime.error ||
            ws.connectionError) && (
            <p className="voice-error" role="alert">
              {voiceConflict ||
                modeError ||
                realtime.error ||
                ws.connectionError}
            </p>
          )}
          <TalkPanel
            emulator
            deviceState={enrollingBrowser || ws.state === "connecting" ||
              (powerRequested && ws.state === "disconnected") || (!booted && isConnected)
              ? VauxrState.CONNECTING
              : acceptPush.current ? VauxrState.ANNOUNCING
                : followUpListening && ws.state === "connected" ? VauxrState.FOLLOW_UP
                  : voiceConflict || modeError ? VauxrState.ERROR
                    : ws.state === "speaking" ? VauxrState.SPEAKING
                      : ws.state === "processing" ? VauxrState.PROCESSING
                        : talkMode !== "realtime" && talking ? VauxrState.LISTENING
                          : isConnected && realtime.state === "stopped" ? VauxrState.IDLE : client.state}
            micMuted={micMuted}
            wakeStatus={wakeStatus}
            onMicMute={handleMicMute}
            onAction={handleAction}
            onActionPress={() => { if (typeof AudioContext === "function") audio.preparePlayback(); }}
            onGesture={gesture => {
              client.button(gesture);
              if (playbackEnabled.current) audio.cue(gesture);
            }}
            noVoice={chatOnly}
            compact={!companionOpen}
            availableModes={availableVoiceModes}
            voiceConflict={!!voiceConflict}
            modeBusy={modeBusy || (!!deviceId && !modeLoaded)}
            transcript={
              talkMode === "realtime" ? realtime.transcript : transcript
            }
            status={
              talkMode === "realtime"
                ? realtime.state === "listening"
                  ? "Listening — speak naturally to interrupt."
                  : realtime.state === "playback" ? "Live reply · mic off"
                    : realtime.state === "mic-permission" ? "Waiting for microphone permission…"
                      : realtime.state === "standby" ? "Click to start listening." : realtime.state
                : undefined
            }
            connectionState={ws.state}
            isConnected={isConnected}
            micUnavailable={micUnavailable}
            talking={
              talkMode === "realtime" ? realtime.state !== "stopped" && realtime.state !== "standby" : talking
            }
            playbackOnly={talkMode === "realtime" && realtime.state === "playback"}
            microphonePending={talkMode === "realtime" && realtime.state === "mic-permission"}
            followUpListening={followUpListening}
            inputLevel={inputLevel}
            outputVolume={outputVolume}
            outputMuted={outputMuted}
            talkMode={talkMode}
            latencyMs={latencyMs}
            onTalkStart={handleTalkStart}
            onTalkEnd={handleTalkEnd}
            onSetVolume={handleSetVolume}
            onToggleMute={handleToggleMute}
            onSetTalkMode={changeMode}
            onInterrupt={handleInterrupt}
          />
          {companionOpen && <details className="card diagnostics">
            <summary>Browser session diagnostics</summary>
            <StatusBar state={ws.state} transcript={transcript} />
            <div className="h-64">
              <EventLog entries={ws.log} onClear={ws.clearLog} />
            </div>
          </details>}
        </Companion>
      }
    />
  );
}

function MicWarning() {
  return (
    <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
      <p>
        <strong className="font-semibold">Microphone unavailable.</strong> Voice
        input requires a secure context. Load this page over HTTPS or via{" "}
        <code className="font-mono text-amber-100">http://localhost</code> —
        browsers block{" "}
        <code className="font-mono text-amber-100">getUserMedia</code> on plain
        HTTP origins like{" "}
        <code className="font-mono text-amber-100">{window.location.host}</code>
        . HTTP administration remains available.
      </p>
    </div>
  );
}
