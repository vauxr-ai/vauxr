import type { WakeWordAdapter } from "@vauxr/sdk";

interface LocalRecognizer extends EventTarget {
  lang: string;
  processLocally: boolean;
  continuous: boolean;
  start(): void;
  abort(): void;
}

interface LocalSpeechOptions { langs: string[]; processLocally: true }

const english = "en-US";
const englishOptions = (): LocalSpeechOptions => ({ langs: [english], processLocally: true });

interface LocalSpeechApi {
  new(): LocalRecognizer;
  available?(options: LocalSpeechOptions): Promise<string>;
  install?(options: LocalSpeechOptions): Promise<boolean>;
}

export const defaultWakePhrase = "hey vauxr";
export const wakePhraseLimit = 64;
const phraseKey = "vauxr.browser.wakePhrase";

export function normalizeWakePhrase(value: string): string | undefined {
  const phrase = value.trim().replace(/\s+/g, " ");
  if (phrase.length <= wakePhraseLimit && /^[a-z]+(?:['’][a-z]+)?(?: [a-z]+(?:['’][a-z]+)?)*$/i.test(phrase))
    return phrase;
}

export function loadWakePhrase(): string {
  try { return normalizeWakePhrase(localStorage.getItem(phraseKey) ?? "") ?? defaultWakePhrase; }
  catch { return defaultWakePhrase; }
}

export function saveWakePhrase(phrase: string) {
  try { localStorage.setItem(phraseKey, phrase); }
  catch { /* The current session can still use the phrase with storage blocked. */ }
}

function tokens(text: string) {
  return text.toLowerCase().replace(/’/g, "'").match(/[\p{L}\p{M}\p{N}]+(?:'[\p{L}\p{M}\p{N}]+)*/gu) ?? [];
}

function speechApi() {
  // Chromium derivatives can expose available() without a local recognition backend.
  const brands = (navigator as Navigator & {
    userAgentData?: { brands: { brand: string }[] };
  }).userAgentData?.brands;
  if (!brands?.some(({ brand }) => brand === "Google Chrome")) return;
  const api = (window as Window & { SpeechRecognition?: LocalSpeechApi }).SpeechRecognition;
  return api?.available ? api : undefined;
}

export function supportsLocalWake(): boolean {
  return !!speechApi();
}

export class WakePackNeeded extends Error {
  constructor(readonly downloading: boolean) {
    super("On-device English recognition is not installed. Use Action.");
  }
}

/** Call directly from the install button to preserve Chrome's user activation. */
export async function installWakePack() {
  const api = speechApi();
  if (!api?.install || !api.available) throw new Error("Installation API unavailable");
  if (await api.install(englishOptions())) return { installed: true, outcome: "install() returned true" };
  // Chrome may report false even if the pack is now available.
  let availability: string;
  try { availability = await api.available(englishOptions()); }
  catch (error) { availability = `check rejected: ${String(error)}`; }
  return {
    installed: availability === "available",
    outcome: `install() returned false; availability: ${availability}`,
  };
}

/** Chrome on-device recognition only; wake matches never become conversation input. */
export function localWakeWord(phrase: () => string = () => defaultWakePhrase): WakeWordAdapter {
  return {
    async start({ signal, onWake, onError }) {
      const api = speechApi();
      if (!api?.available) throw new Error("On-device wake word is not supported here. Use Action.");
      let availability: string;
      try { availability = await api.available(englishOptions()); }
      catch { throw new Error("Chrome could not check on-device recognition. Use Action."); }
      if (signal.aborted) return;
      if (availability !== "available") {
        if (api.install && (availability === "downloadable" || availability === "downloading"))
          throw new WakePackNeeded(availability === "downloading");
        throw new Error("On-device English recognition is not installed. Use Action.");
      }
      const expected = tokens(phrase());
      const recognizer = new api();
      // Do not fall back to a prefixed or remote speech service.
      if (!("processLocally" in recognizer)) throw new Error("On-device wake word is unavailable. Use Action.");
      recognizer.lang = english;
      recognizer.processLocally = true;
      recognizer.continuous = true;
      await new Promise<void>((resolve, reject) => {
        let ended = false;
        let started = false;
        const fail = (message: string) => {
          ended = true;
          const error = new Error(message);
          if (started) onError(error);
          else reject(error);
        };
        signal.addEventListener("abort", () => {
          if (!ended) recognizer.abort();
          resolve();
        }, { once: true });
        recognizer.addEventListener("start", () => { started = true; resolve(); }, { once: true });
        recognizer.addEventListener("result", (event) => {
          if (signal.aborted || ended) return;
          const speech = event as Event & {
            resultIndex: number;
            results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>;
          };
          for (let index = speech.resultIndex; index < speech.results.length; index++) {
            const result = speech.results[index];
            if (!result.isFinal) continue;
            // Require a phrase at the start of the utterance, not inside a word or sentence.
            const heard = tokens(result[0].transcript);
            if (expected.length && expected.every((word, offset) => word === heard[offset])) {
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
