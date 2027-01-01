import { VauxrState, type DeviceGesture } from "@vauxr/sdk";
import DeviceEmulator from "./DeviceEmulator";
import type { EmulatorWakeProps } from "./EmulatorWake";
import TalkButton from "./TalkButton";
import MicLevelMeter from "./MicLevelMeter";
import VolumeSlider from "./VolumeSlider";
import Icon from "./Icon";
import type { ConnectionState } from "../hooks/useWebSocket";

import type { BrowserVoice, BrowserVoiceChange } from "../browserVoice";

interface Props extends EmulatorWakeProps {
  emulator?: boolean;
  deviceState?: VauxrState;
  bootAt?: number | null;
  coldStart?: boolean;
  micMuted?: boolean;
  soundEffects?: boolean;
  onSoundEffects?: () => void;
  onMicMute?: () => void;
  onAction?: () => void;
  onActionPress?: () => void;
  onGesture?: (gesture: DeviceGesture) => void;
  compact?: boolean;
  noVoice?: boolean;
  status?: string;
  modeBusy?: boolean;
  availableModes?: BrowserVoice["mode"][];
  voiceConflict?: boolean;
  connectionState: ConnectionState;
  isConnected: boolean;
  micUnavailable: boolean;
  talking: boolean;
  playbackOnly?: boolean;
  receiveOnly?: boolean;
  microphonePending?: boolean;
  rtcStarting?: boolean;
  waking?: boolean;
  followUpListening: boolean;
  inputLevel: number;
  outputVolume: number;
  outputMuted: boolean;
  voice: BrowserVoice;
  latencyMs: number | null;
  onTalkStart: () => void;
  onTalkEnd: () => void;
  onSetVolume: (value: number) => void;
  onToggleMute: () => void;
  onVoiceChange: (change: BrowserVoiceChange) => void;
  onInterrupt: () => void;
}

const STATE_HELPER: Record<ConnectionState, string> = {
  connecting: "Connecting browser voice…",
  disconnected: "Connect browser voice, then choose when to listen.",
  connected: "Hold the button or press Spacebar.",
  listening: "Vauxr is listening — release to send.",
  processing: "Thinking…",
  speaking: "Vauxr is responding.",
};

export default function TalkPanel(props: Props) {
  const {
    connectionState,
    isConnected,
    micUnavailable,
    talking,
    followUpListening,
    inputLevel,
    outputVolume,
    outputMuted,
    voice,
    latencyMs,
    onTalkStart,
    onTalkEnd,
    onSetVolume,
    onToggleMute,
    onVoiceChange,
    onInterrupt,
  } = props;

  if (props.noVoice) return (
    <aside aria-label="Talk panel" className="talk-panel talk-chat-only">
      <p role="status">Chat-only · Voice unavailable. Use text below.</p>
    </aside>
  );

  const buttonDisabled =
    !isConnected ||
    micUnavailable ||
    props.modeBusy === true ||
    props.voiceConflict === true;

  const hold = voice.transport === "websocket" && voice.interaction === "hold";
  const live = voice.mode === "live";
  const settingsDisabled = !!props.modeBusy || !isConnected;
  const modeUnavailable = (mode: BrowserVoice["mode"]) =>
    props.availableModes != null && !props.availableModes.includes(mode);
  const helper = !isConnected
    ? STATE_HELPER.disconnected
    : props.waking
      ? "Waking voice engine..."
      : props.status ??
      (connectionState === "processing" || connectionState === "speaking"
        ? STATE_HELPER[connectionState]
        : !hold
          ? talking
            ? "Listening continuously — speak to interrupt."
            : "Click to start listening."
          : STATE_HELPER[connectionState]);

  return (
    <aside
      aria-label="Talk panel"
      className={`talk-panel flex flex-col ${props.compact ? "talk-compact" : ""}`}
    >
      {props.emulator ? <DeviceEmulator
        state={props.deviceState ?? VauxrState.DISCONNECTED}
        bootAt={props.bootAt ?? null}
        coldStart={props.coldStart}
        mode={voice.mode}
        rtcStarting={props.rtcStarting}
        waking={props.waking}
        powered={isConnected}
        disabled={buttonDisabled || !!props.micMuted}
        pushToTalk={hold}
        cancelable={talking && !hold && props.deviceState !== VauxrState.STANDBY}
        micMuted={!!props.micMuted}
        outputMuted={outputMuted}
        playbackOnly={props.playbackOnly}
        receiveOnly={props.receiveOnly}
        soundEffects={props.soundEffects ?? true}
        handsFreeDisabled={settingsDisabled || voice.transport === "webrtc"}
        handsFreeTitle={
          voice.transport === "webrtc"
            ? "Hands-Free (WebRTC uses Hands-Free)"
            : !hold
              ? "Hands-Free active — switch to Push-to-Talk"
              : "Push-to-Talk active — switch to Hands-Free"
        }
        onSoundEffects={props.onSoundEffects ?? (() => {})}
        onToggleHandsFree={() => onVoiceChange({ interaction: hold ? "toggle" : "hold" })}
        wakePack={props.wakePack}
        onAction={props.onAction ?? onTalkStart}
        onActionPress={props.onActionPress}
        onStart={onTalkStart}
        onEnd={onTalkEnd}
        onMicMute={props.onMicMute ?? (() => {})}
        onGesture={props.onGesture ?? (() => {})}
      /> : <div
        hidden={props.compact && !isConnected}
        className="voice-stage flex flex-col items-center justify-center gap-8"
      >
        <div className="flex flex-col items-center gap-5">
          <TalkButton
            toggle={!hold}
            disabled={buttonDisabled}
            active={talking}
            playbackOnly={props.playbackOnly}
            microphonePending={props.microphonePending}
            processing={connectionState === "processing"}
            speaking={connectionState === "speaking"}
            followUp={
              followUpListening &&
              !talking &&
              connectionState !== "processing" &&
              connectionState !== "speaking"
            }
            onTalkStart={onTalkStart}
            onTalkEnd={onTalkEnd}
          />
          <p
            data-testid="talk-helper"
            className="text-center text-[11px] uppercase tracking-[0.2em] text-zinc-500"
          >
            {helper}
          </p>
        </div>

        {connectionState === "speaking" && (
          <button
            type="button"
            onClick={onInterrupt}
            className="focus-ring inline-flex items-center gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-500/20"
          >
            <Icon name="stop" size={14} />
            Interrupt
          </button>
        )}
      </div>}

      <div className="voice-settings space-y-5 border-t border-white/5 px-5 py-5">
        <div className="browser-voice-settings">
          <VoiceChoice label="Transport" choices={[
            { label: "WebSocket", checked: voice.transport === "websocket", disabled: live,
              select: () => onVoiceChange({ transport: "websocket" }) },
            { label: "WebRTC", checked: voice.transport === "webrtc",
              select: () => onVoiceChange({ transport: "webrtc" }) },
          ]} disabled={settingsDisabled} />
          <VoiceChoice label="Voice Mode" choices={[
            { label: "Pipeline", checked: !live, disabled: modeUnavailable("pipeline"),
              select: () => onVoiceChange({ mode: "pipeline" }) },
            { label: "Live", checked: live, disabled: modeUnavailable("live"),
              select: () => onVoiceChange({ mode: "live" }) },
          ]} disabled={settingsDisabled} />
        </div>

        <MicLevelMeter level={inputLevel} active={talking} />

        <VolumeSlider
          value={outputVolume}
          muted={outputMuted}
          onChange={onSetVolume}
          onToggleMute={onToggleMute}
        />

        <div className="flex items-center justify-between border-t border-white/5 pt-3 text-[10px] uppercase tracking-[0.2em] text-zinc-500">
          <span>Latency</span>
          <span
            className={
              latencyMs == null ? "text-zinc-500" : "font-mono text-zinc-300"
            }
          >
            {latencyMs == null ? "—" : `${latencyMs} ms`}
          </span>
        </div>
      </div>
    </aside>
  );
}


function VoiceChoice({ label, choices, disabled }: {
  label: string;
  disabled: boolean;
  choices: { label: string; checked: boolean; disabled?: boolean; select: () => void }[];
}) {
  return <div className="browser-voice-choice">
    <span className="text-xs font-medium">{label}</span>
    <div role="radiogroup" aria-label={label} className="browser-voice-segments">
      {choices.map(choice => <button key={choice.label} type="button" role="radio" className="focus-ring"
        aria-checked={choice.checked} disabled={disabled || choice.disabled}
        onClick={choice.select}>{choice.label}</button>)}
    </div>
  </div>;
}
