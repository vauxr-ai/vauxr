/// <reference types="vite/client" />
import { useState } from "react";
import { createWebAudioAdapter, type AudioAdapter, type AudioCaptureOptions } from "@vauxr/sdk";
import workletUrl from "@vauxr/sdk/pcm-capture.worklet.js?url&no-inline";

export function useAudio(options: AudioCaptureOptions | ((pcm: Int16Array) => void), shared?: AudioAdapter) {
  const [audio] = useState(() => shared ?? createWebAudioAdapter({}, workletUrl));
  audio.configure(typeof options === "function" ? { onPcmChunk: options } : options);
  return audio;
}

export function browserAudio() { return createWebAudioAdapter({}, workletUrl); }
