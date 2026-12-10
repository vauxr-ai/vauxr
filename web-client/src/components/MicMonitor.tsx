import { useEffect, useRef } from "react";
import type { MicTelemetry } from "@vauxr/sdk";

export type WatchMic = (listener: (sample: MicTelemetry | undefined) => void) => () => void;

const POINTS = 128; // Approximately seven seconds at the worklet's nominal 18 Hz.
const dbfs = (rms: number) => rms > 0 ? Math.max(-90, 20 * Math.log10(rms)) : -90;
const traces = [
  ["micRms", "Mic", "--accent", []],
  ["noiseFloorRms", "Floor", "--muted", [2, 3]],
  ["quietThreshold", "Gate", "--monitor-gate", [6, 3]],
] as const;

export default function MicMonitor({ watchMic }: { watchMic: WatchMic }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const values = useRef<HTMLDListElement>(null);

  useEffect(() => {
    const el = canvas.current!;
    const ctx = el.getContext("2d");
    const readouts = values.current!.querySelectorAll("dd");
    const history: MicTelemetry[] = [];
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
      if (!history.length) return;
      const style = getComputedStyle(el);
      for (const [key, , ink, dash] of traces) {
        ctx.beginPath();
        ctx.strokeStyle = style.getPropertyValue(ink).trim();
        ctx.lineWidth = key === "micRms" ? 1.5 : 1;
        ctx.setLineDash([...dash]);
        history.forEach((sample, i) => {
          const x = width * (POINTS - history.length + i) / (POINTS - 1);
          const y = 2 + (height - 4) * dbfs(sample[key]) / -90;
          if (i) ctx.lineTo(x, y);
          else ctx.moveTo(x, y);
        });
        ctx.stroke();
      }
    };

    const unsubscribe = watchMic(sample => {
      if (sample) {
        if (history.length === POINTS) history.shift();
        history.push(sample);
      } else {
        history.length = 0;
      }
      traces.forEach(([key], i) => {
        readouts[i].textContent = sample ? `${Math.round(dbfs(sample[key]))} dBFS` : "—";
      });
      readouts[3].textContent = sample ? `${Math.round(sample.prerollMs)} ms` : "—";
      draw();
    });
    const resize = typeof ResizeObserver === "function" ? new ResizeObserver(draw) : undefined;
    resize?.observe(el);
    const theme = new MutationObserver(draw);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    window.addEventListener("resize", draw);
    return () => {
      unsubscribe();
      resize?.disconnect();
      theme.disconnect();
      window.removeEventListener("resize", draw);
    };
  }, [watchMic]);

  return <div className="mic-monitor">
    <dl ref={values} className="mic-monitor-values">
      {traces.map(([key, label]) => <div key={key} data-trace={key}><dt>{label}</dt><dd>—</dd></div>)}
      <div><dt>Lag</dt><dd>—</dd></div>
    </dl>
    <canvas ref={canvas} role="img" aria-label="Recent microphone level, calibrated noise floor and quiet threshold" />
  </div>;
}
