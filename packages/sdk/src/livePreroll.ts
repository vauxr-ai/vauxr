const WORKLET_URL = new URL("./live-preroll.worklet.js", import.meta.url).href;

/** A muted-until-ready RTP source, never wired to local speakers. */
export function createLivePreroll() {
  const context = new AudioContext();
  let source: MediaStreamAudioSourceNode | undefined;
  let node: AudioWorkletNode | undefined;
  let destination: MediaStreamAudioDestinationNode | undefined;
  let disposed = false;

  // Resume while the initiating gesture is still available, and load the
  // worklet in parallel with microphone permission.
  const running = context.resume();
  const loaded = context.audioWorklet
    ? context.audioWorklet.addModule(WORKLET_URL)
    : Promise.reject(new Error("Live microphone requires AudioWorklet support"));
  const ready = Promise.all([running, loaded]);

  return {
    ready,
    attach(input: MediaStream) {
      source = context.createMediaStreamSource(input);
      node = new AudioWorkletNode(context, "live-preroll", {
        channelCount: 1, channelCountMode: "explicit", outputChannelCount: [1],
      });
      destination = context.createMediaStreamDestination();
      destination.channelCount = 1;
      source.connect(node).connect(destination);
      return destination.stream;
    },
    release() { node?.port.postMessage("release"); },
    pause() {
      destination?.stream.getAudioTracks().forEach(track => { track.enabled = false; });
      source?.disconnect();
      node?.port.postMessage("pause");
    },
    resume() {
      if (source && node) source.connect(node);
      node?.port.postMessage("release");
      destination?.stream.getAudioTracks().forEach(track => { track.enabled = true; });
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      destination?.stream.getTracks().forEach(track => track.stop());
      source?.disconnect();
      node?.disconnect();
      node?.port.close();
      void context.close().catch(() => {});
    },
  };
}
