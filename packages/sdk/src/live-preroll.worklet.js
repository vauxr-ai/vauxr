const QUIET_SECONDS = 0.2;
const LEAD_SECONDS = 0.15;
const TELEMETRY_HZ = 18;
const DEFAULT_FLOOR = 0.0024;
const MAX_FLOOR = 0.012;

// Stay on the render thread: only scalar diagnostics cross the message port.
class LivePrerollProcessor extends AudioWorkletProcessor {
  constructor({ processorOptions } = {}) {
    super();
    const { monitor, noiseFloorRms } = processorOptions ?? {};
    this.mode = monitor ? "monitor" : "hold";
    this.ring = new Float32Array(monitor ? 0 : sampleRate * 10);
    this.activity = new Uint8Array(this.ring.length);
    this.floor = Number.isFinite(noiseFloorRms) ? Math.max(0, Math.min(MAX_FLOOR, noiseFloorRms)) : DEFAULT_FLOOR;
    this.head = this.size = this.quietSamples = this.learningSamples = 0;
    this.quietMin = this.quietMax = 0;
    this.meterSamples = this.meterEnergy = 0;
    this.fadeLength = Math.max(1, Math.round(sampleRate * 0.003));
    this.fadeIn = 0;
    this.skippedTail = undefined;
    this.lastEmitted = this.spliceOffset = this.spliceRemaining = 0;
    this.port.onmessage = ({ data }) => {
      if (data === "pause") {
        this.head = this.size = this.quietSamples = this.learningSamples = 0;
        this.meterSamples = this.meterEnergy = 0;
        this.fadeIn = this.spliceRemaining = this.lastEmitted = 0;
        this.skippedTail = undefined;
        this.ring.fill(0);
        this.mode = "paused";
      } else if (data === "release") {
        if (this.mode === "hold") this.trimHeld();
        this.mode = "live";
      } else if (this.mode === "paused" && Number.isFinite(data?.noiseFloorRms)) {
        this.floor = Math.max(0, Math.min(MAX_FLOOR, data.noiseFloorRms));
      }
    };
  }

  trimHeld() {
    let first = 0;
    let index = this.head;
    while (first < this.size && !this.activity[index]) {
      first++;
      if (++index === this.ring.length) index = 0;
    }
    const trim = first === this.size ? this.size : Math.max(0, first - Math.round(sampleRate * LEAD_SECONDS));
    this.head = (this.head + trim) % this.ring.length;
    this.size -= trim;
    // Ramp only within retained quiet; never fade the detected onset.
    if (this.size && trim) this.fadeIn = Math.min(first - trim, this.fadeLength);
  }

  updateFloor(rms, length) {
    // Follow quieter blocks quickly. Require a sustained low-level interval
    // before slowly rising, so normal speech and isolated transients do not
    // teach the estimator a higher noise floor.
    if (rms < this.floor) {
      this.floor += (rms - this.floor) * -Math.expm1(-length / (sampleRate * 1));
    }
    if (rms <= 0.03) {
      if (this.learningSamples) {
        this.quietMin = Math.min(this.quietMin, rms);
        this.quietMax = Math.max(this.quietMax, rms);
      }
      if (!this.learningSamples || this.quietMax > this.quietMin * 1.6) {
        this.learningSamples = 0;
        this.quietMin = this.quietMax = rms;
      }
      const stable = Math.ceil(sampleRate * 0.3);
      this.learningSamples += length;
      if (this.learningSamples >= stable) {
        const target = Math.min(this.quietMin, MAX_FLOOR);
        if (target > this.floor) {
          this.floor += (target - this.floor) * -Math.expm1(-this.learningSamples / (sampleRate * 8));
        }
        this.learningSamples = 0;
      }
    } else {
      this.learningSamples = 0;
    }
  }

  // Compensate only the change in quiet baseline across an omitted span,
  // tapering it away without fading or shifting the returning speech itself.
  joinAfterSkip(sample, previous) {
    if (this.skippedTail !== undefined) {
      this.spliceOffset = previous - this.skippedTail;
      this.spliceRemaining = this.fadeLength;
      this.skippedTail = undefined;
    }
    if (!this.spliceRemaining) return sample;
    return sample + this.spliceOffset * this.spliceRemaining-- / this.fadeLength;
  }

  process(inputs, outputs) {
    const input = inputs[0]?.[0];
    const output = outputs[0][0];
    if (this.mode === "paused") return true;
    let energy = 0;
    let peak = 0;
    if (input) for (const sample of input) {
      energy += sample * sample;
      peak = Math.max(peak, Math.abs(sample));
    }
    const rms = Math.sqrt(energy / output.length);
    const gate = Math.max(0.002, Math.min(0.03, this.floor * 2.5));
    const quiet = rms <= gate && peak <= gate * 3;
    // Missing input still advances media time but isn't a room measurement.
    if (input) this.updateFloor(rms, output.length);
    if (this.mode !== "monitor") this.render(input, output, quiet);

    this.meterEnergy += energy;
    this.meterSamples += output.length;
    if (this.meterSamples >= sampleRate / TELEMETRY_HZ) {
      this.port.postMessage({
        micRms: Math.sqrt(this.meterEnergy / this.meterSamples),
        noiseFloorRms: this.floor,
        quietThreshold: gate,
        prerollMs: this.size * 1000 / sampleRate,
      });
      this.meterEnergy = this.meterSamples = 0;
    }
    return true;
  }

  render(input, output, quiet) {
    const cap = this.ring.length;
    if (this.mode === "hold") {
      for (let i = 0; i < output.length; i++) {
        const tail = (this.head + this.size) % cap;
        this.ring[tail] = input?.[i] ?? 0;
        this.activity[tail] = quiet ? 0 : 1;
        if (this.size === cap) this.head = (this.head + 1) % cap;
        else this.size++;
      }
      return;
    }

    const trigger = Math.ceil(sampleRate * QUIET_SECONDS);
    const skip = this.size > 0 && quiet && this.quietSamples >= trigger;
    this.quietSamples = this.size && quiet ? Math.min(trigger, this.quietSamples + output.length) : 0;
    for (let i = 0; i < output.length; i++) {
      let sample = input?.[i] ?? 0;
      if (this.size) {
        output[i] = this.ring[this.head];
        if (this.fadeIn) {
          output[i] *= 1 - this.fadeIn / this.fadeLength;
          this.fadeIn--;
        }
        this.head = (this.head + 1) % cap;
        this.size--;
        if (skip) {
          this.skippedTail = sample;
        } else {
          const tail = (this.head + this.size) % cap;
          sample = this.joinAfterSkip(sample, this.size ? this.ring[(tail + cap - 1) % cap] : output[i]);
          this.ring[tail] = sample;
          this.size++;
        }
      } else {
        output[i] = this.joinAfterSkip(sample, this.lastEmitted);
      }
      this.lastEmitted = output[i];
    }
  }
}

registerProcessor("live-preroll", LivePrerollProcessor);
