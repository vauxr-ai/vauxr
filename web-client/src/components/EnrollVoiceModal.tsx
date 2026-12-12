import { useEffect, useRef, useState, type RefObject } from "react";
import Modal from "./Modal";
import Icon from "./Icon";
import { encodePcm16ToWavBase64 } from "../hooks/wavEncoder";
import type { ApiHuman } from "../hooks/useHumans";

export const ENROLL_PHRASES = [
  "Hey Vauxr, what is on my calendar today?",
  "Turn off the living room lights and set a timer for ten minutes.",
  "Remind me tomorrow morning to check the weather forecast.",
  "Play some quiet music while I finish reading in the kitchen.",
] as const;

const MIN_RECORD_MS = 1200;
const MAX_RECORD_MS = 8000;

interface Props {
  human: ApiHuman;
  returnFocus: RefObject<HTMLElement>;
  onClose: () => void;
  onSave: (samplesBase64: string[]) => Promise<void>;
  onClear: () => Promise<void>;
}

export default function EnrollVoiceModal({
  human,
  returnFocus,
  onClose,
  onSave,
  onClear,
}: Props) {
  const [step, setStep] = useState(0);
  const [samples, setSamples] = useState<(string | null)[]>(() =>
    ENROLL_PHRASES.map(() => null),
  );
  const [recording, setRecording] = useState(false);
  const [elapsedMs, setElapsedMs] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const streamRef = useRef<MediaStream | null>(null);
  const ctxRef = useRef<AudioContext | null>(null);
  const procRef = useRef<ScriptProcessorNode | null>(null);
  const chunksRef = useRef<Float32Array[]>([]);
  const sampleRateRef = useRef(16000);
  const startTimeRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const stopTracks = () => {
    if (timerRef.current !== null) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    try {
      procRef.current?.disconnect();
    } catch {
      // ignore
    }
    procRef.current = null;
    if (ctxRef.current) {
      void ctxRef.current.close().catch(() => {});
      ctxRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
  };

  useEffect(() => {
    return () => {
      stopTracks();
    };
  }, []);

  const stopRecording = () => {
    if (!recording) return;
    const duration = Date.now() - startTimeRef.current;
    const chunks = chunksRef.current;
    const rate = sampleRateRef.current;
    chunksRef.current = [];
    stopTracks();
    setRecording(false);

    if (duration < MIN_RECORD_MS || chunks.length === 0) {
      setError("Recording was too short. Speak the full phrase naturally.");
      setElapsedMs(0);
      return;
    }

    const totalLen = chunks.reduce((acc, c) => acc + c.length, 0);
    const merged = new Float32Array(totalLen);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }

    try {
      const encoded = encodePcm16ToWavBase64(merged, rate);
      setSamples((prev) => {
        const next = [...prev];
        next[step] = encoded;
        return next;
      });
      setError("");
      if (step < ENROLL_PHRASES.length - 1) {
        setStep((s) => s + 1);
        setElapsedMs(0);
      }
    } catch {
      setError("Could not encode recording. Try recording this phrase again.");
    }
  };

  const startRecording = async () => {
    if (recording || busy) return;
    setError("");
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("Microphone access is unavailable in this browser.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
      const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      const ctx = new AudioCtx();
      const source = ctx.createMediaStreamSource(stream);
      const processor = ctx.createScriptProcessor(4096, 1, 1);
      chunksRef.current = [];
      sampleRateRef.current = ctx.sampleRate;
      processor.onaudioprocess = (ev) => {
        const channel = ev.inputBuffer.getChannelData(0);
        chunksRef.current.push(new Float32Array(channel));
      };
      source.connect(processor);
      processor.connect(ctx.destination);

      streamRef.current = stream;
      ctxRef.current = ctx;
      procRef.current = processor;
      startTimeRef.current = Date.now();
      setElapsedMs(0);
      setRecording(true);

      timerRef.current = setInterval(() => {
        const ms = Date.now() - startTimeRef.current;
        setElapsedMs(ms);
        if (ms >= MAX_RECORD_MS) {
          stopRecording();
        }
      }, 100);
    } catch {
      stopTracks();
      setError("Microphone permission was denied or unavailable.");
    }
  };

  const completedCount = samples.filter(Boolean).length;
  const allRecorded = completedCount === ENROLL_PHRASES.length;
  const currentRecorded = samples[step] !== null;

  async function handleSave() {
    const ready = samples.filter((s): s is string => s !== null);
    if (ready.length < 3 || busy) return;
    setBusy(true);
    setError("");
    try {
      await onSave(ready);
      onClose();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Unable to save voiceprint. Try again.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleClear() {
    if (busy || recording) return;
    setBusy(true);
    setError("");
    try {
      await onClear();
      onClose();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Unable to clear voiceprint. Try again.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={human.has_voiceprint ? "Re-enroll voice" : "Enroll voice"}
      className="enroll-voice-modal"
      returnFocus={returnFocus}
      onClose={() => {
        if (!busy) {
          stopTracks();
          onClose();
        }
      }}
    >
      <p>
        Record {ENROLL_PHRASES.length} short phrases for <strong>{human.name}</strong>.
        Only the voiceprint embedding is saved; raw audio is discarded immediately.
      </p>

      <div className="enroll-progress" aria-label="Enrollment progress">
        <div className="enroll-progress-header">
          <span>
            Phrase {step + 1} of {ENROLL_PHRASES.length}
          </span>
          <span>
            {completedCount} / {ENROLL_PHRASES.length} recorded
          </span>
        </div>
        <div className="enroll-progress-steps" role="tablist" aria-label="Enrollment phrases">
          {ENROLL_PHRASES.map((_, idx) => {
            const done = samples[idx] !== null;
            const active = idx === step;
            return (
              <button
                key={idx}
                type="button"
                role="tab"
                aria-selected={active}
                disabled={recording || busy}
                className={`enroll-step-dot ${active ? "is-active" : ""} ${done ? "is-done" : ""}`}
                onClick={() => {
                  setStep(idx);
                  setElapsedMs(0);
                  setError("");
                }}
                aria-label={`Phrase ${idx + 1}${done ? " (recorded)" : ""}`}
              />
            );
          })}
        </div>
      </div>

      <blockquote className="enroll-phrase-card">
        “{ENROLL_PHRASES[step]}”
      </blockquote>

      <div className="enroll-recorder">
        <button
          type="button"
          className={`enroll-record-btn ${recording ? "is-recording" : ""}`}
          disabled={busy}
          onClick={() => (recording ? stopRecording() : void startRecording())}
        >
          <Icon name={recording ? "stop" : "mic"} size={18} />
          <span>
            {recording
              ? `Stop (${(elapsedMs / 1000).toFixed(1)}s)`
              : currentRecorded
                ? "Re-record phrase"
                : "Record phrase"}
          </span>
        </button>
        {currentRecorded && !recording && (
          <span className="enroll-recorded-badge" role="status">
            Phrase {step + 1} recorded
          </span>
        )}
      </div>

      {error && <p role="alert">{error}</p>}
      {busy && <p role="status">Saving voiceprint…</p>}

      <div className="modal-actions">
        {human.has_voiceprint && (
          <button
            type="button"
            disabled={busy || recording}
            onClick={() => void handleClear()}
          >
            Clear voiceprint
          </button>
        )}
        <button
          type="button"
          disabled={busy || recording}
          onClick={() => {
            stopTracks();
            onClose();
          }}
        >
          Cancel
        </button>
        <button
          type="button"
          className="button-primary"
          disabled={busy || recording || !allRecorded}
          onClick={() => void handleSave()}
        >
          {busy ? "Saving…" : "Save voiceprint"}
        </button>
      </div>
    </Modal>
  );
}
