import type { WakeWordAdapter } from "@vauxr/client";

interface LocalRecognizer extends EventTarget {
  lang: string;
  processLocally: boolean;
  continuous: boolean;
  start(): void;
  abort(): void;
}

interface LocalSpeechApi {
  new(): LocalRecognizer;
  available?(options: { langs: string[]; processLocally: true }): Promise<string>;
}

export function localWakeWord(): WakeWordAdapter {
  return {
    async start({ signal, onWake, onError }) {
      // Chromium derivatives can expose available() without an on-device
      // recognition backend. Only probe the supported Google Chrome product.
      const brands = (navigator as Navigator & {
        userAgentData?: { brands: { brand: string }[] };
      }).userAgentData?.brands;
      if (!brands?.some(({ brand }) => brand === "Google Chrome"))
        throw new Error("On-device wake word is not supported here. Use Action.");
      const api = (window as Window & { SpeechRecognition?: LocalSpeechApi }).SpeechRecognition;
      if (!api?.available) throw new Error("On-device wake word is not supported here. Use Action.");
      const language = "en-US";
      if (await api.available({ langs: [language], processLocally: true }) !== "available")
        throw new Error("On-device English recognition is not installed. Use Action.");
      if (signal.aborted) return;
      const recognizer = new api();
      // Do not fall back to a prefixed or remote speech service.
      if (!("processLocally" in recognizer)) throw new Error("On-device wake word is unavailable. Use Action.");
      recognizer.lang = language;
      recognizer.processLocally = true;
      recognizer.continuous = true;
      await new Promise<void>((resolve, reject) => {
        let ended = false;
        const fail = (message: string) => {
          ended = true;
          const error = new Error(message);
          reject(error);
          onError(error);
        };
        signal.addEventListener("abort", () => {
          if (!ended) recognizer.abort();
          resolve();
        }, { once: true });
        recognizer.addEventListener("start", () => resolve(), { once: true });
        recognizer.addEventListener("result", (event) => {
          if (signal.aborted) return;
          const speech = event as Event & {
            resultIndex: number;
            results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>;
          };
          for (let index = speech.resultIndex; index < speech.results.length; index++) {
            const result = speech.results[index];
            if (result.isFinal && /^hey nova[.!?]?$/i.test(result[0].transcript.trim())) {
              onWake();
              return;
            }
          }
        });
        recognizer.addEventListener("error", (event) => {
          if (signal.aborted) return;
          const { error } = event as Event & { error?: string };
          if (error === "no-speech") return; // onend restarts the local recognizer.
          fail(error === "not-allowed" || error === "service-not-allowed"
            ? "Wake word microphone permission denied. Use Action or allow microphone access."
            : "On-device wake word stopped. Use Action.");
        });
        recognizer.addEventListener("end", () => {
          if (signal.aborted || ended) return;
          // Engines may stop after silence even with continuous recognition.
          try { recognizer.start(); } catch { fail("On-device wake word stopped. Use Action."); }
        });
        try { recognizer.start(); } catch { fail("On-device wake word could not start. Use Action."); }
      });
    },
  };
}
