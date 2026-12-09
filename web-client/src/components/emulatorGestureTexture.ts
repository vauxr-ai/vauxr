import { gestureDepths, gestureSamples } from "./emulatorFire";
import type { Light } from "./emulatorLights";

const turn = Math.PI * 2;
const threshold = .002;

export function diffuserDepth(radius: number, outer: number, channel: number) {
  return (outer - radius) / channel;
}

export function createGestureTexture(canvas: HTMLCanvasElement, ctx: CanvasRenderingContext2D) {
  const light = new Float32Array(gestureSamples * gestureDepths * 4);
  let image: ImageData | null = null;
  let pixels: { offset: number; left: number; right: number; angular: number; radial: number }[] = [];
  let visible = false;
  let lastChannel = 0;
  let channelFraction = 0;

  const resize = () => {
    const cssSize = canvas.getBoundingClientRect().width;
    const cssChannel = parseFloat(getComputedStyle(canvas).getPropertyValue("--channel-width"));
    const size = Math.round(cssSize * window.devicePixelRatio);
    if (!size || !(cssChannel > 0)) return;
    const channel = cssChannel * size / cssSize;
    if (image && image.width === size && channel === lastChannel) return;
    lastChannel = channel;
    canvas.width = canvas.height = size;
    image = ctx.createImageData(size, size);
    pixels = [];
    const outer = size / 2;
    channelFraction = channel / outer;
    // Precompute the annulus lookup on layout changes, not in the animation loop.
    // Extra edge pixels avoid resampling artifacts under the soft CSS mask.
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
      const dx = x + .5 - outer, dy = y + .5 - outer;
      const h = diffuserDepth(Math.hypot(dx, dy), outer, channel);
      if (h < -1 / channel || h > 1 + 1 / channel) continue;
      const angle = (Math.atan2(dx, -dy) / turn + 1) % 1 * gestureSamples;
      const depth = Math.max(0, Math.min(1, h)) * (gestureDepths - 1);
      const column = Math.floor(angle), row = Math.min(gestureDepths - 2, Math.floor(depth));
      const start = row * gestureSamples;
      pixels.push({
        offset: (y * size + x) * 4,
        left: (start + column) * 4,
        right: (start + (column + 1) % gestureSamples) * 4,
        angular: angle - column, radial: depth - row,
      });
    }
  };

  const clear = () => {
    if (visible) ctx.clearRect(0, 0, canvas.width, canvas.height);
    visible = false;
    light.fill(0);
  };

  const paint = (sample: ((column: number, row: number) => Light) | null, blend: number) => {
    if (!image || (!sample && !visible)) return false;
    let hasLight = false;
    for (let row = 0; row < gestureDepths; row++) for (let column = 0; column < gestureSamples; column++) {
      const i = (row * gestureSamples + column) * 4;
      const [r, g, b, a] = sample?.(column, row) ?? [0, 0, 0, 0];
      // Interpolate premultiplied light so fading sparks don't pick up black fringes.
      light[i] += (r * a - light[i]) * blend;
      light[i + 1] += (g * a - light[i + 1]) * blend;
      light[i + 2] += (b * a - light[i + 2]) * blend;
      light[i + 3] += (a - light[i + 3]) * blend;
      hasLight ||= light[i + 3] > threshold;
    }
    if (!hasLight) {
      clear();
      return false;
    }
    const out = image.data;
    const stride = gestureSamples * 4;
    for (const { offset, left, right, angular, radial } of pixels) {
      const a = interpolate(left + 3, right + 3, angular, radial);
      out[offset + 3] = a * 255;
      if (a <= threshold) continue;
      const scale = 255 / a;
      out[offset] = interpolate(left, right, angular, radial) * scale;
      out[offset + 1] = interpolate(left + 1, right + 1, angular, radial) * scale;
      out[offset + 2] = interpolate(left + 2, right + 2, angular, radial) * scale;
    }
    ctx.putImageData(image, 0, 0);
    visible = true;
    return true;

    function interpolate(left: number, right: number, angular: number, radial: number) {
      const outer = light[left] + (light[right] - light[left]) * angular;
      const inner = light[left + stride] + (light[right + stride] - light[left + stride]) * angular;
      return outer + (inner - outer) * radial;
    }
  };

  return { resize, clear, paint, get channelFraction() { return channelFraction; } };
}
