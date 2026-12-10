// Stay on the render thread: no message-port PCM, timers or catch-up bursts.
const QUIET_SECONDS = 0.2;
const QUIET_RMS = 0.001; // -60 dBFS
const QUIET_PEAK = 0.003;

class LivePrerollProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ring = new Float32Array(sampleRate * 10);
    this.head = this.size = 0;
    this.mode = "hold";
    this.quietSamples = 0;
    this.port.onmessage = ({ data }) => {
      if (data === "pause") {
        this.head = this.size = 0;
        this.ring.fill(0);
        this.quietSamples = 0;
        this.mode = "paused";
      } else if (data === "release") {
        this.mode = "live";
      }
    };
  }

  process(inputs, outputs) {
    const input = inputs[0]?.[0];
    const output = outputs[0][0];
    if (this.mode === "paused") return true;
    if (this.mode === "live" && !this.size) {
      this.quietSamples = 0;
      for (let i = 0; i < output.length; i++) output[i] = input?.[i] ?? 0;
      return true;
    }

    let skipIncoming = false;
    if (this.mode === "live") {
      // Check the current block before skipping: even a short onset above
      // the peak threshold must survive. Splice only near-zero samples to
      // limit clicks, after first retaining a short pause.
      let energy = 0;
      let peak = 0;
      for (let i = 0; i < output.length; i++) {
        const sample = input?.[i] ?? 0;
        energy += sample * sample;
        peak = Math.max(peak, Math.abs(sample));
      }
      if (peak <= QUIET_PEAK && energy <= QUIET_RMS ** 2 * output.length) {
        const trigger = Math.ceil(sampleRate * QUIET_SECONDS);
        skipIncoming = this.quietSamples >= trigger;
        this.quietSamples = Math.min(trigger, this.quietSamples + output.length);
      } else {
        this.quietSamples = 0;
      }
    }

    for (let i = 0; i < output.length; i++) {
      const sample = input?.[i] ?? 0;
      if (this.mode === "hold") {
        // Keep the newest window if negotiation outlasts the cap.
        this.ring[(this.head + this.size) % this.ring.length] = sample;
        if (this.size === this.ring.length) this.head = (this.head + 1) % this.ring.length;
        else this.size++;
      } else if (this.size) {
        output[i] = this.ring[this.head];
        this.head = (this.head + 1) % this.ring.length;
        this.size--;
        if (!skipIncoming) {
          this.ring[(this.head + this.size) % this.ring.length] = sample;
          this.size++;
        }
      } else {
        output[i] = sample;
      }
    }
    return true;
  }
}

registerProcessor("live-preroll", LivePrerollProcessor);
