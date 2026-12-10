import { useEffect, useRef } from "react";
import { MIC_HISTORY_MS, type MicHistory } from "../hooks/micHistory";
// A stopped or suspended meter must not leave the pill lit between captures.
const SPEAKING_FRESH_MS = 250;
const dbfs = (rms: number) => rms > 0 ? Math.max(-90, 20 * Math.log10(rms)) : -90;
const traces = [
  ["micRms", "Mic", "--accent", []],
  ["noiseFloorRms", "Noise Floor", "--muted", [2, 3]],
  ["quietThreshold", "Speaking Gate", "--monitor-gate", [6, 3]],
] as const;

const states = { filling: "Filling", draining: "Draining", holding: "Holding", idle: "Idle" };

export default function MicMonitor({ history }: { history: MicHistory }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const values = useRef<HTMLDListElement>(null);
  const lagState = useRef<HTMLElement>(null);
  const lagBar = useRef<HTMLSpanElement>(null);
  const speaking = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    const el = canvas.current!;
    const ctx = el.getContext("2d");
    const readouts = values.current!.querySelectorAll("dd");
    const draw = () => {
      if (!ctx) return;
      const { width, height } = el.getBoundingClientRect();
      const ratio = window.devicePixelRatio || 1;
      if (!width || !height) return;
      const pixelsWide = Math.round(width * ratio);
      const pixelsHigh = Math.round(height * ratio);
      if (el.width !== pixelsWide) el.width = pixelsWide;
      if (el.height !== pixelsHigh) el.height = pixelsHigh;
      ctx.setTransform(pixelsWide / width, 0, 0, pixelsHigh / height, 0, 0);
      ctx.clearRect(0, 0, width, height);
      const { points, at } = history.snapshot();
      if (!points.length) return;
      const style = getComputedStyle(el);
      for (const [key, , ink, dash] of traces) {
        ctx.beginPath();
        ctx.strokeStyle = style.getPropertyValue(ink).trim();
        ctx.lineWidth = key === "micRms" ? 1.5 : 1;
        ctx.setLineDash([...dash]);
        let connected = false;
        for (const { at: timestamp, sample } of points) {
          if (!sample) { connected = false; continue; }
          const x = width * (1 - (at - timestamp) / MIC_HISTORY_MS);
          const y = 2 + (height - 4) * dbfs(sample[key]) / -90;
          if (connected) ctx.lineTo(x, y);
          else ctx.moveTo(x, y);
          connected = true;
        }
        ctx.stroke();
      }
    };

    const updateSpeaking = () => {
      const { current, points, at } = history.snapshot();
      const latest = points[points.length - 1];
      const active = !!current && !!latest && at - latest.at < SPEAKING_FRESH_MS &&
        current.micRms > current.quietThreshold;
      const pill = speaking.current!;
      pill.dataset.active = String(active);
      pill.setAttribute("aria-hidden", String(!active));
    };
    const update = () => {
      const { current: sample } = history.snapshot();
      traces.forEach(([key], i) => {
        readouts[i].textContent = sample ? `${Math.round(dbfs(sample[key]))} dBFS` : "—";
      });
      const ms = sample?.prerollMs ?? 0;
      const state = sample?.prerollState ?? "idle";
      readouts[3].textContent = sample ? `${Math.round(ms)} ms` : "—";
      lagState.current!.textContent = states[state];
      lagBar.current!.dataset.state = ms > 0 ? state : "idle";
      lagBar.current!.style.inlineSize = `${Math.min(100, ms / 100)}%`;
      updateSpeaking();
      draw();
    };
    const unsubscribe = history.subscribe(update);
    update();
    // Advance the time axis through gaps without waking capture or the app.
    const clock = window.setInterval(() => { updateSpeaking(); draw(); }, 100);
    const resize = typeof ResizeObserver === "function" ? new ResizeObserver(draw) : undefined;
    resize?.observe(el);
    const theme = new MutationObserver(draw);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    window.addEventListener("resize", draw);
    return () => {
      unsubscribe();
      window.clearInterval(clock);
      resize?.disconnect();
      theme.disconnect();
      window.removeEventListener("resize", draw);
    };
  }, [history]);

  return <div className="mic-monitor">
    <dl ref={values} className="mic-monitor-values">
      {traces.map(([key, label]) => <div key={key} data-trace={key}><dt>{label}</dt><dd>—</dd></div>)}
      <div className="mic-monitor-lag">
        <dt>Lag · <span ref={lagState}>Idle</span></dt><dd>—</dd>
        <span className="mic-monitor-lag-track" aria-hidden="true"><span ref={lagBar} /></span>
      </div>
    </dl>
    <div className="mic-monitor-plot">
      <span className="mic-monitor-speaking" ref={speaking} data-active="false" aria-hidden="true">SPEAKING</span>
      <canvas ref={canvas} role="img" aria-label="Recent microphone level, calibrated noise floor and quiet threshold" />
    </div>
  </div>;
}
