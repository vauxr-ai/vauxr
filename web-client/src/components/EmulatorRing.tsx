import { useLayoutEffect, useRef } from "react";
import { VauxrState, type VauxrMode } from "@vauxr/sdk";
import { bootSeconds, pixelCount, samplePixel, standbySeconds } from "./emulatorLights";

const textureSize = 256;

export default function EmulatorRing({ state, mode, powered, muted, bootAt }: {
  state: VauxrState; mode: VauxrMode; powered: boolean; muted: boolean; bootAt: number | null;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const bootOrigin = useRef(0);
  useLayoutEffect(() => {
    bootOrigin.current = Math.floor(Math.random() * pixelCount);
  }, [bootAt]);
  useLayoutEffect(() => {
    const ctx = canvas.current?.getContext("2d");
    if (!ctx) return;
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const visibleState = !powered && state !== VauxrState.CONNECTING ? VauxrState.DISCONNECTED : state;
    const start = performance.now();
    let frame = 0;
    let lastPaint = -Infinity;
    let cycle = -1;
    let origin = 0;
    // The conic texture interpolates neighboring LEDs behind one diffuser.
    // Only the decorative canvas paints per frame; controls and geometry stay put.
    const paint = (now: number) => {
      if (now - lastPaint >= 15 || motion.matches) {
        lastPaint = now;
        const elapsed = Math.max(0, (now - start) / 1000);
        const sinceBoot = bootAt === null ? Infinity : Math.max(0, (now - bootAt) / 1000);
        const boot = visibleState === VauxrState.IDLE && sinceBoot < bootSeconds;
        if (visibleState === VauxrState.STANDBY && Math.floor(elapsed / standbySeconds) !== cycle) {
          cycle = Math.floor(elapsed / standbySeconds);
          origin = Math.floor(Math.random() * pixelCount);
        }
        const gradient = ctx.createConicGradient(-Math.PI / 2, textureSize / 2, textureSize / 2);
        for (let i = 0; i <= pixelCount; i++) {
          const [hue, intensity] = samplePixel(visibleState, i % pixelCount, boot ? sinceBoot : elapsed,
            boot ? bootOrigin.current : origin, { mode, boot, muted: powered && muted, reduced: motion.matches });
          gradient.addColorStop(i / pixelCount, `hsl(${hue} 97% 62% / ${intensity})`);
        }
        ctx.clearRect(0, 0, textureSize, textureSize);
        ctx.fillStyle = gradient;
        ctx.fillRect(0, 0, textureSize, textureSize);
        if (motion.matches || (powered && muted) || visibleState === VauxrState.DISCONNECTED ||
            (visibleState === VauxrState.IDLE && !boot) ||
            (visibleState === VauxrState.ERROR && elapsed >= 1.2)) return;
      }
      frame = requestAnimationFrame(paint);
    };
    const refresh = () => {
      cancelAnimationFrame(frame);
      lastPaint = -Infinity;
      paint(performance.now());
    };
    motion.addEventListener("change", refresh);
    refresh();
    return () => {
      motion.removeEventListener("change", refresh);
      cancelAnimationFrame(frame);
    };
  }, [state, mode, powered, muted, bootAt]);
  return <span className="emulator-ring" aria-hidden="true">
    <canvas ref={canvas} width={textureSize} height={textureSize} />
  </span>;
}
