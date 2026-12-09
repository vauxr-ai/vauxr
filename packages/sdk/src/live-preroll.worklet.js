// Stay on the render thread: no message-port PCM, timers or catch-up bursts.
class LivePrerollProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ring = new Float32Array(Math.round(sampleRate * 2.75));
    this.head = this.size = 0;
    this.mode = "hold";
    this.port.onmessage = ({ data }) => {
      if (data === "pause") {
        this.head = this.size = 0;
        this.ring.fill(0);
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
    for (let i = 0; i < output.length; i++) {
      const sample = input?.[i] ?? 0;
      if (this.mode === "hold") {
        // Keep the newest window if negotiation outlasts the cap.
        this.ring[(this.head + this.size) % this.ring.length] = sample;
        if (this.size === this.ring.length) this.head = (this.head + 1) % this.ring.length;
        else this.size++;
      } else if (this.size) {
        // At 1x playback, forwarding new samples without gaps retains the
        // startup delay for this active stretch. Standby drops that delay.
        output[i] = this.ring[this.head];
        this.ring[(this.head + this.size) % this.ring.length] = sample;
        this.head = (this.head + 1) % this.ring.length;
      } else {
        output[i] = sample;
      }
    }
    return true;
  }
}

registerProcessor("live-preroll", LivePrerollProcessor);
