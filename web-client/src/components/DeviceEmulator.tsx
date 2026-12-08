import { VauxrState, type DeviceGesture } from "@vauxr/client";
import TalkButton from "./TalkButton";

const stateLabel: Record<VauxrState, string> = {
  disconnected: "Powered off",
  connecting: "Starting",
  idle: "Ready",
  listening: "Listening",
  listening_realtime: "Live listening",
  processing: "Thinking",
  speaking: "Speaking",
  follow_up: "Listening for follow-up",
  warm_quiet: "Warm quiet · voice input paused",
  announcing: "Playing announcement",
  error: "Voice needs attention",
};

interface Props {
  state: VauxrState;
  disabled: boolean;
  powered: boolean;
  pushToTalk: boolean;
  cancelable: boolean;
  micMuted: boolean;
  wakeStatus?: string;
  onAction: () => void;
  onStart: () => void;
  onEnd: () => void;
  onMicMute: () => void;
  onGesture: (gesture: DeviceGesture) => void;
}

export default function DeviceEmulator(props: Props) {
  const stopping = props.cancelable || [
    VauxrState.LISTENING, VauxrState.LISTENING_REALTIME, VauxrState.SPEAKING,
    VauxrState.PROCESSING, VauxrState.ANNOUNCING, VauxrState.FOLLOW_UP,
  ].includes(props.state);
  const label = props.state === VauxrState.CONNECTING && stopping ? "Cancel startup"
    : props.state === VauxrState.PROCESSING ? "Cancel processing" :
    [VauxrState.SPEAKING, VauxrState.ANNOUNCING].includes(props.state) ? "Stop reply" :
    stopping ? "Stop listening" : "Wake device";
  return (
    <div className="voice-stage emulator-stage" data-state={props.state}>
      <div className="emulator-face">
        <span className="emulator-ring" aria-hidden="true" />
        {props.pushToTalk && !stopping ? (
          <TalkButton disabled={props.disabled} active={false}
            onTalkStart={props.onStart} onTalkEnd={props.onEnd} />
        ) : props.pushToTalk && props.state === VauxrState.LISTENING ? (
          <TalkButton disabled={props.disabled} active
            onTalkStart={props.onStart} onTalkEnd={props.onEnd} />
        ) : (
          <button type="button" className="emulator-action focus-ring"
            aria-label={`Action: ${label}`} disabled={props.disabled} onClick={props.onAction}>
            Action
          </button>
        )}
      </div>
      <p role="status" className="emulator-state">
        {stateLabel[props.state]}{props.micMuted ? " · Mic muted" : ""}
      </p>
      <button type="button" className="emulator-mute focus-ring"
        disabled={!props.powered} aria-pressed={props.micMuted} onClick={props.onMicMute}>
        {props.micMuted ? "Unmute microphone" : "Mute microphone"}
      </button>
      {props.wakeStatus && !props.micMuted && <p role="status" className="emulator-wake">{props.wakeStatus}</p>}
      {props.powered && <details className="emulator-gestures">
        <summary>Action gestures</summary>
        <div>
          <button type="button" onClick={() => props.onGesture("double_press")}>Double press</button>
          <button type="button" onClick={() => props.onGesture("triple_press")}>Triple press</button>
          <button type="button" onClick={() => props.onGesture("long_press")}>Long press</button>
        </div>
      </details>}
    </div>
  );
}
