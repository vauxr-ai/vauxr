import { useLayoutEffect, useRef } from "react";
import { VauxrState, type VauxrMode } from "@vauxr/sdk";
import { bootSeconds, pixelCount, samplePixel } from "./emulatorLights";

export default function EmulatorRing({ state, mode, powered, muted }: {
  state: VauxrState; mode: VauxrMode; powered: boolean; muted: boolean;
}) {
  const ring = useRef<HTMLSpanElement>(null);
  const powerOn = useRef<number | null>(null);
  const bootOrigin = useRef(0);
  useLayoutEffect(() => {
    if (powered && powerOn.current === null) {
      powerOn.current = performance.now();
      bootOrigin.current = Math.floor(Math.random() * pixelCount);
    } else if (!powered) powerOn.current = null;

    const motion = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const start = performance.now();
    const pixels = Array.from(ring.current!.children) as HTMLElement[];
    let frame = 0;
    let lastPaint = -Infinity;
    let cycle = -1;
    let origin = 0;
    // Write frame values to the lenses directly so animation never rerenders the controls.
    const paint = (now: number) => {
      if (now - lastPaint >= 15 || motion?.matches) {
        lastPaint = now;
        const elapsed = Math.max(0, (now - start) / 1000);
        const sinceOn = powerOn.current === null ? Infinity : (now - powerOn.current) / 1000;
        const boot = state === VauxrState.IDLE && sinceOn < bootSeconds;
        const visibleState = !powered && state !== VauxrState.CONNECTING
          ? VauxrState.DISCONNECTED : state;
        if (visibleState === VauxrState.STANDBY && Math.floor(elapsed / 1.86) !== cycle) {
          cycle = Math.floor(elapsed / 1.86);
          origin = Math.floor(Math.random() * pixelCount);
        }
        pixels.forEach((pixel, index) => {
          const [hue, intensity] = samplePixel(visibleState, index, boot ? sinceOn : elapsed,
            boot ? bootOrigin.current : origin, { mode, boot, muted: powered && muted, reduced: Boolean(motion?.matches) });
          pixel.style.setProperty("--pixel-ink", visibleState === VauxrState.FOLLOW_UP && !muted ? "rgb(255 120 0)" : `hsl(${hue} 100% 50%)`);
          pixel.style.setProperty("--pixel-intensity", intensity.toFixed(3));
        });
        if (motion?.matches || (powered && muted) || visibleState === VauxrState.DISCONNECTED ||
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
    motion?.addEventListener("change", refresh);
    refresh();
    return () => {
      motion?.removeEventListener("change", refresh);
      cancelAnimationFrame(frame);
    };
  }, [state, mode, powered, muted]);
  return <span className="emulator-ring" aria-hidden="true" ref={ring}>
    {Array.from({ length: pixelCount }, (_, i) => {
      const angle = (i / pixelCount - .25) * 2 * Math.PI;
      return <span className="emulator-pixel" key={i}
        style={{ left: `${50 + 46 * Math.cos(angle)}%`, top: `${50 + 46 * Math.sin(angle)}%` }} />;
    })}
  </span>;
}
