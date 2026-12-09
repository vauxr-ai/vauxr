import { useLayoutEffect, useRef, type MutableRefObject } from "react";
import { VauxrState, type DeviceGesture, type VauxrMode } from "@vauxr/sdk";
import { bootSeconds, gestureDuration, gestureLight, gestureLightingAllowed, gestureSamples, holdLight,
  holdProgress, lightBlend, pixelCount, samplePixel, standbySeconds } from "./emulatorLights";

const textureSize = 256;

export interface RingControls {
  play: (gesture: DeviceGesture) => void;
  hold: (down: boolean) => void;
}

export default function EmulatorRing({ state, mode, powered, muted, bootAt, controls }: {
  state: VauxrState; mode: VauxrMode; powered: boolean; muted: boolean; bootAt: number | null;
  controls: MutableRefObject<RingControls | null>;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const effect = useRef<{ gesture: DeviceGesture; start: number } | null>(null);
  const heldSince = useRef<number | null>(null);
  const blend = useRef(new Float32Array(gestureSamples * 4));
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
        const alpha = lightBlend(now - lastPaint);
        lastPaint = now;
        const allowed = gestureLightingAllowed(visibleState, motion.matches);
        if (!allowed) {
          effect.current = null;
          heldSince.current = null;
          blend.current.fill(0);
        }
        const active = effect.current;
        const gestureAge = active ? (now - active.start) / 1000 : 0;
        if (active && gestureAge >= gestureDuration(active.gesture)) effect.current = null;
        const progress = heldSince.current === null ? 0 : holdProgress(now - heldSince.current);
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
        let hasLight = false;
        if (allowed && (active || progress || blend.current.some((value) => value > .002))) {
          const layer = ctx.createConicGradient(-Math.PI / 2, textureSize / 2, textureSize / 2);
          const values = blend.current;
          for (let i = 0; i < gestureSamples; i++) {
            const fraction = i / gestureSamples;
            const [r, g, b, a] = progress ? holdLight(progress, fraction)
              : active ? gestureLight(active.gesture, gestureAge, fraction * Math.PI * 2)
              : [0, 0, 0, 0];
            const index = i * 4;
            // Smooth premultiplied light so a dark sample doesn't muddy a fading ember.
            values[index] += (r * a - values[index]) * alpha;
            values[index + 1] += (g * a - values[index + 1]) * alpha;
            values[index + 2] += (b * a - values[index + 2]) * alpha;
            values[index + 3] += (a - values[index + 3]) * alpha;
            hasLight ||= values[index + 3] > .002;
            const opacity = values[index + 3];
            const color = opacity > .002
              ? `rgb(${values[index] / opacity * 255} ${values[index + 1] / opacity * 255} ${values[index + 2] / opacity * 255} / ${opacity})`
              : "transparent";
            layer.addColorStop(fraction, color);
            if (i === 0) layer.addColorStop(1, color);
          }
          if (hasLight) {
            ctx.fillStyle = layer;
            ctx.fillRect(0, 0, textureSize, textureSize);
          }
        }
        if (effect.current || heldSince.current !== null || hasLight) {
          frame = requestAnimationFrame(paint);
          return;
        }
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
    const wakePainter = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(paint);
    };
    controls.current = {
      play: (gesture) => {
        if (!gestureLightingAllowed(visibleState, motion.matches)) return;
        heldSince.current = null;
        effect.current = { gesture, start: performance.now() };
        wakePainter();
      },
      hold: (down) => {
        if (down && !gestureLightingAllowed(visibleState, motion.matches)) return;
        if (!down && heldSince.current === null) return;
        heldSince.current = down ? performance.now() : null;
        wakePainter();
      },
    };
    motion.addEventListener("change", refresh);
    refresh();
    return () => {
      controls.current = null;
      motion.removeEventListener("change", refresh);
      cancelAnimationFrame(frame);
    };
  }, [state, mode, powered, muted, bootAt, controls]);
  return <span className="emulator-ring" aria-hidden="true">
    <canvas ref={canvas} width={textureSize} height={textureSize} />
  </span>;
}
