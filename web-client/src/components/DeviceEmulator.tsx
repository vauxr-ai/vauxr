import { useLayoutEffect, useRef, type PointerEvent } from "react";
import { VauxrState, type DeviceGesture, type VauxrMode } from "@vauxr/sdk";
import Icon from "./Icon";
import EmulatorWake, { type EmulatorWakeProps } from "./EmulatorWake";
import EmulatorRing, { type RingControls } from "./EmulatorRing";
import { longPressMs } from "./emulatorLights";
import TalkButton from "./TalkButton";

const stateLabel: Record<VauxrState, string> = {
  disconnected: "Powered off",
  connecting: "Starting",
  idle: "Ready",
  listening: "Listening",
  processing: "Thinking",
  speaking: "Speaking",
  follow_up: "Listening for follow-up",
  standby: "Standby · voice input paused",
  announcing: "Playing announcement",
  error: "Voice needs attention",
};

const clickGapMs = 250;

interface Props extends EmulatorWakeProps {
  state: VauxrState;
  bootAt: number | null;
  coldStart?: boolean;
  rtcStarting?: boolean;
  waking?: boolean;
  mode: VauxrMode;
  disabled: boolean;
  powered: boolean;
  pushToTalk: boolean;
  cancelable: boolean;
  micMuted: boolean;
  outputMuted?: boolean;
  playbackOnly?: boolean;
  receiveOnly?: boolean;
  soundEffects: boolean;
  handsFreeDisabled?: boolean;
  handsFreeTitle?: string;
  onSoundEffects: () => void;
  onToggleHandsFree?: () => void;
  onAction: () => void;
  onActionPress?: () => void;
  onStart: () => void;
  onEnd: () => void;
  onMicMute: () => void;
  onGesture: (gesture: DeviceGesture) => void;
}

export default function DeviceEmulator(props: Props) {
  const stopping = !!props.waking || props.cancelable || [
    VauxrState.LISTENING, VauxrState.SPEAKING,
    VauxrState.PROCESSING, VauxrState.ANNOUNCING, VauxrState.FOLLOW_UP,
  ].includes(props.state);
  const disabled = props.disabled && !(stopping && props.powered);
  const timed = !disabled && !props.pushToTalk && !stopping;
  const pending = useRef<{ timer?: ReturnType<typeof setTimeout>; pointer?: number; count: number }>({ count: 0 });
  const ring = useRef<RingControls | null>(null);
  const emitGesture = (gesture: DeviceGesture) => {
    ring.current?.play(gesture);
    callbacks.current.onGesture(gesture);
  };
  const ignoreClick = useRef(false);
  const callbacks = useRef(props);
  callbacks.current = props;
  const reset = () => {
    ring.current?.hold(false);
    if (pending.current.timer !== undefined) clearTimeout(pending.current.timer);
    pending.current = { count: 0 };
  };
  // A pending wake must not fire after power, mode, or voice state changes.
  useLayoutEffect(() => {
    window.addEventListener("blur", reset);
    return () => {
      window.removeEventListener("blur", reset);
      reset();
    };
  }, [props.mode, props.state, timed]);

  const startPress = (event: PointerEvent<HTMLButtonElement>) => {
    if (!event.isPrimary || event.button !== 0) return;
    ignoreClick.current = timed;
    if (!timed) return;
    const press = pending.current;
    if (press.pointer !== undefined) return;
    if (press.timer !== undefined) clearTimeout(press.timer);
    press.pointer = event.pointerId;
    press.count = Math.min(3, press.count + 1);
    event.currentTarget.setPointerCapture(event.pointerId);
    ring.current?.hold(true);
    press.timer = setTimeout(() => {
      press.count = 0; // A long press consumes any preceding taps.
      emitGesture("long_press");
    }, longPressMs);
  };

  const endPress = (event: PointerEvent<HTMLButtonElement>) => {
    const press = pending.current;
    if (press.pointer !== event.pointerId) return;
    if (press.timer !== undefined) clearTimeout(press.timer);
    press.pointer = undefined;
    ring.current?.hold(false);
    if (!press.count) return;
    // Resume audio while browser user activation is still available, without
    // requesting the microphone or playing a wake cue until a single tap wins.
    callbacks.current.onActionPress?.();
    press.timer = setTimeout(() => {
      const count = press.count;
      reset();
      if (count === 1) callbacks.current.onAction();
      else emitGesture(count === 2 ? "double_press" : "triple_press");
    }, clickGapMs);
  };

  const cancelPress = (event: PointerEvent<HTMLButtonElement>) => {
    if (pending.current.pointer === event.pointerId) reset();
  };
  const label = (props.waking || props.rtcStarting || props.state === VauxrState.CONNECTING) && stopping ? "Cancel startup"
    : props.state === VauxrState.PROCESSING ? "Cancel processing" :
    [VauxrState.SPEAKING, VauxrState.ANNOUNCING].includes(props.state) ? "Stop reply" :
    stopping ? "Stop listening" : "Wake device";
  const micLabel = props.micMuted ? "Unmute microphone" : "Mute microphone";
  const soundLabel = props.soundEffects ? "Disable sound effects" : "Enable sound effects";
  const handsFree = !props.pushToTalk;
  const handsFreeTitle =
    props.handsFreeTitle ??
    (handsFree ? "Hands-Free active — switch to Push-to-Talk" : "Push-to-Talk active — switch to Hands-Free");
  const baseStateText = props.waking
    ? "Waking voice engine..."
    : props.rtcStarting && props.state === VauxrState.IDLE
      ? (props.receiveOnly ? "Preparing reply · Mic off" : "")
      : props.rtcStarting && props.state === VauxrState.LISTENING
        ? "You can start speaking"
        : props.playbackOnly
          ? "Live reply · Mic off"
          : props.state === VauxrState.LISTENING && props.mode === "live"
            ? "Live listening"
            : stateLabel[props.state];
  const activeVoiceState =
    props.state !== VauxrState.DISCONNECTED &&
    (props.state !== VauxrState.IDLE || !!props.waking || !!props.receiveOnly || !!props.playbackOnly);
  const stateText = baseStateText
    ? baseStateText +
      (props.micMuted ? " · Mic muted" : "") +
      (props.outputMuted && activeVoiceState ? " · Output muted" : "")
    : "";

  return (
    <div className="voice-stage emulator-stage" data-state={props.state}>
      <div className="emulator-face">
        <EmulatorRing controls={ring} state={props.state} mode={props.mode} powered={props.powered} muted={props.micMuted} bootAt={props.bootAt} coldStart={props.coldStart} />
        {props.pushToTalk && !stopping ? (
          <TalkButton emulatorFace disabled={props.disabled} active={false}
            onTalkStart={props.onStart} onTalkEnd={props.onEnd} />
        ) : props.pushToTalk && props.state === VauxrState.LISTENING ? (
          <TalkButton emulatorFace disabled={props.disabled} active
            onTalkStart={props.onStart} onTalkEnd={props.onEnd} />
        ) : (
          <button type="button" className="emulator-action focus-ring"
            aria-label={`Action: ${label}`} disabled={disabled}
            onPointerDown={startPress} onPointerUp={endPress}
            onPointerCancel={cancelPress} onLostPointerCapture={cancelPress}
            onPointerMove={event => {
              if (pending.current.pointer !== event.pointerId) return;
              const bounds = event.currentTarget.getBoundingClientRect();
              if (event.clientX < bounds.left || event.clientX > bounds.right ||
                  event.clientY < bounds.top || event.clientY > bounds.bottom) cancelPress(event);
            }}
            onContextMenu={event => { if (timed) event.preventDefault(); }}
            onClick={event => {
              if (event.detail === 0 || !ignoreClick.current) {
                reset();
                props.onAction();
              }
              ignoreClick.current = false;
            }}>
            push
          </button>
        )}
      </div>
      <p role="status" className="emulator-state voice-status-line" title={stateText}>{stateText}</p>
      <div className="emulator-audio-controls" role="group" aria-label="Voice Assistant controls">
        <button type="button" className="emulator-audio-toggle focus-ring"
          aria-label={micLabel} title={micLabel} aria-pressed={props.micMuted}
          disabled={!props.powered} onClick={props.onMicMute}>
          <Icon name={props.micMuted ? "mic-off" : "mic"} />
        </button>
        <button type="button" className="emulator-audio-toggle focus-ring"
          aria-label={soundLabel} title={soundLabel} aria-pressed={props.soundEffects}
          onClick={props.onSoundEffects}>
          <Icon name={props.soundEffects ? "music-note" : "music-note-off"} />
        </button>
        <button type="button" className="emulator-audio-toggle focus-ring"
          aria-label="Hands-Free" title={handsFreeTitle} aria-pressed={handsFree}
          disabled={props.handsFreeDisabled ?? !props.powered} onClick={props.onToggleHandsFree}>
          <Icon name="hands-free" />
        </button>
      </div>
      <EmulatorWake wakePack={props.micMuted ? undefined : props.wakePack} />
    </div>
  );
}
