const WORKLET_URL = new URL("./live-preroll.worklet.js", import.meta.url).href;

export interface MicTelemetry {
  micRms: number;
  noiseFloorRms: number;
  quietThreshold: number;
  prerollMs: number;
  prerollState: "filling" | "draining" | "holding" | "idle";
}

interface MicWorkletOptions {
  monitor?: boolean;
  quietSeconds?: number;
  onInput?: () => void;
  noiseFloorRms?: number;
  onTelemetry?: (sample: MicTelemetry) => void;
}

/** A muted-until-ready RTP source, never wired to local speakers. */
export function createLivePreroll(options: MicWorkletOptions = {}) {
  const context = new AudioContext();
  let source: MediaStreamAudioSourceNode | undefined;
  let node: AudioWorkletNode | undefined;
  let destination: MediaStreamAudioDestinationNode | undefined;
  let sink: GainNode | undefined;
  let disposed = false;
  let reporting = true;

  // Resume while the initiating gesture is still available, and load the
  // worklet in parallel with microphone permission.
  const running = context.resume();
  const loaded = context.audioWorklet
    ? context.audioWorklet.addModule(WORKLET_URL)
    : Promise.reject(new Error("WebRTC microphone requires AudioWorklet support"));
  const ready = Promise.all([running, loaded]);

  return {
    ready,
    attach(input: MediaStream) {
      source = context.createMediaStreamSource(input);
      node = new AudioWorkletNode(context, "live-preroll", {
        channelCount: 1, channelCountMode: "explicit", outputChannelCount: [1],
        processorOptions: { monitor: options.monitor, noiseFloorRms: options.noiseFloorRms,
          quietSeconds: options.quietSeconds, reportInput: !!options.onInput },
      });
      node.port.onmessage = (event: MessageEvent<MicTelemetry | "input">) => {
        if (disposed || !reporting) return;
        if (event.data === "input") options.onInput?.();
        else options.onTelemetry?.(event.data);
      };
      source.connect(node);
    },
    sender() {
      if (!node) throw new Error("Live microphone has no source");
      if (!destination) {
        destination = context.createMediaStreamDestination();
        destination.channelCount = 1;
        node.connect(destination);
      }
      return destination.stream;
    },
    monitor() {
      if (!node) throw new Error("Microphone monitor has no source");
      // A silent sink keeps the worklet pulled without routing mic audio to speakers.
      sink = context.createGain();
      sink.gain.value = 0;
      node.connect(sink).connect(context.destination);
    },
    release() { node?.port.postMessage("release"); },
    pause() {
      reporting = false;
      destination?.stream.getAudioTracks().forEach(track => { track.enabled = false; });
      source?.disconnect();
      node?.port.postMessage("pause");
    },
    resume(noiseFloorRms?: number) {
      if (source && node) source.connect(node);
      reporting = true;
      if (noiseFloorRms !== undefined) node?.port.postMessage({ noiseFloorRms });
      node?.port.postMessage("release");
      destination?.stream.getAudioTracks().forEach(track => { track.enabled = true; });
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      destination?.stream.getTracks().forEach(track => track.stop());
      source?.disconnect();
      node?.disconnect();
      sink?.disconnect();
      node?.port.close();
      void context.close().catch(() => {});
    },
  };
}
