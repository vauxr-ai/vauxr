export const gestureSamples = 64;
export const gestureDepths = 24;

const columns = gestureSamples;
const rows = gestureDepths;
const wrap = columns - 1;
const stepSeconds = 1 / 60;
const sparkCount = 16;

/** Stateful polar heat field: row zero is the outer rim, and heat flows toward push. */
export function createFire(seed: number) {
  let rng = seed >>> 0 || 1;
  const random = () => {
    rng ^= rng << 13;
    rng ^= rng >>> 17;
    rng ^= rng << 5;
    return (rng >>> 0) / 4294967296;
  };
  let heat = new Float32Array(rows * columns);
  let next = new Float32Array(heat.length);
  const embers = new Float32Array(heat.length);
  const fuel = new Float32Array(columns);
  const drift = new Float32Array(columns);
  // Spark positions, velocities, and brightness share one fixed-size pool.
  const sparks = new Float32Array(sparkCount * 5);
  let cursor = 0;
  let tick = 0;

  function step() {
    for (let c = 0; c < columns; c++) {
      fuel[c] = .89 * fuel[c] + .11 * random();
      drift[c] = .9 * drift[c] + .1 * (random() - .5);
    }
    for (let c = 0; c < columns; c++) {
      const plume = .54 * fuel[c] + .23 * (fuel[(c - 1) & wrap] + fuel[(c + 1) & wrap]);
      next[c] = .81 + .19 * plume;
      // The first row above the rim injects intermittent plumes, rather than
      // advecting a uniform sheet of rim heat across the entire lens.
      next[columns + c] = Math.max(.12, Math.min(1, (plume - .29) * 3.8));
    }
    for (let r = 2; r < rows; r++) {
      const row = r * columns, upstream = row - columns;
      for (let c = 0; c < columns; c++) {
        const wind = drift[c] - drift[(c + r * 3) & wrap];
        const neighbor = (c + (wind < 0 ? -1 : 1)) & wrap;
        const source = heat[upstream + c];
        const advected = source + (heat[upstream + neighbor] - source) * Math.abs(wind);
        const value = .28 * heat[row + c] + .72 * advected;
        next[row + c] = Math.max(0, value * .979 - .012 - .009 * fuel[(c + r) & wrap]);
      }
    }
    const previous = heat;
    heat = next;
    next = previous;

    if (random() < .45) {
      const i = cursor * 5;
      cursor = (cursor + 1) % sparkCount;
      sparks[i] = random() * columns;
      sparks[i + 1] = 6 + random() * 6;
      sparks[i + 2] = (random() - .5) * .27;
      sparks[i + 3] = .30 + random() * .49;
      sparks[i + 4] = .58 + random() * .42;
    }
    embers.fill(0);
    for (let i = 0; i < sparks.length; i += 5) {
      const depth = sparks[i + 1];
      const brightness = sparks[i + 4];
      if (brightness <= .055 || depth >= rows - 1) continue;
      const angle = sparks[i];
      const c = Math.floor(angle), r = Math.floor(depth);
      const x = angle - c, y = depth - r;
      const left = (r * columns) + (c & wrap);
      const right = (r * columns) + ((c + 1) & wrap);
      embers[left] += brightness * (1 - x) * (1 - y);
      embers[right] += brightness * x * (1 - y);
      embers[left + columns] += brightness * (1 - x) * y;
      embers[right + columns] += brightness * x * y;
      sparks[i] += sparks[i + 2];
      sparks[i + 1] += sparks[i + 3];
      sparks[i + 4] *= .966;
    }
  }

  function advance(age: number) {
    const target = Math.max(0, Math.floor(age / stepSeconds) + 1);
    // An inactive tab should not replay a long backlog on its next frame.
    tick = Math.max(tick, target - 4);
    while (tick < target) {
      step();
      tick++;
    }
  }

  return {
    advance,
    step,
    heatAt: (column: number, row: number) => heat[row * columns + (column & wrap)],
    sparkAt: (column: number, row: number) => embers[row * columns + (column & wrap)],
  };
}

const warm = [[.19, .003, 0], [.83, .027, .003], [1, .25, .013], [1, .65, .13], [1, .94, .67]];
const blue = [[.06, .01, .32], [.13, .16, .91], [.08, .49, 1], [.17, .83, 1], [.76, .98, 1]];

// Palette entries are linearly interpolated in RGB before the screen-space interpolation.
function palette(stops: number[][]) {
  return Float32Array.from({ length: 256 * 3 }, (_, i) => {
    const t = Math.floor(i / 3) / 255 * (stops.length - 1);
    const lower = Math.min(stops.length - 2, Math.floor(t));
    const channel = i % 3;
    return stops[lower][channel] + (stops[lower + 1][channel] - stops[lower][channel]) * (t - lower);
  });
}
const warmRamp = palette(warm);
const blueRamp = palette(blue);

export function fireLight(fire: ReturnType<typeof createFire>, blue: boolean, envelope: number, column: number, row: number) {
  const heat = fire.heatAt(column, row), spark = fire.sparkAt(column, row);
  const color = Math.min(255, Math.round((heat + spark * .88) * 255)) * 3;
  const ramp = blue ? blueRamp : warmRamp;
  const brightness = Math.min(1, heat * 1.09 + spark * 1.4) * envelope;
  return [ramp[color], ramp[color + 1], ramp[color + 2], brightness] as const;
}
