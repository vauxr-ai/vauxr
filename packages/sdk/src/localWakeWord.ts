import type { WakeWordAdapter } from "./adapters.js";

interface LocalRecognizer extends EventTarget {
  lang: string;
  processLocally: boolean;
  continuous: boolean;
  maxAlternatives: number;
  phrases?: object[];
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

const sessionPhrases = new Map<string, string>();
const scopedPhraseKey = (agentId: string) => agentId ? `${phraseKey}.${encodeURIComponent(agentId)}` : phraseKey;

export function loadWakePhrase(agentId = ""): string {
  const key = scopedPhraseKey(agentId);
  try {
    return sessionPhrases.get(key) ?? normalizeWakePhrase(localStorage.getItem(key) ?? "")
      ?? normalizeWakePhrase(localStorage.getItem(phraseKey) ?? "") ?? defaultWakePhrase;
  } catch { return sessionPhrases.get(key) ?? defaultWakePhrase; }
}

export function saveWakePhrase(phrase: string, agentId = ""): void {
  const key = scopedPhraseKey(agentId);
  try { localStorage.setItem(key, phrase); sessionPhrases.delete(key); }
  catch { sessionPhrases.set(key, phrase); }
}

function tokens(text: string): string[] {
  return text.toLowerCase().replace(/’/g, "'").match(/[\p{L}\p{M}\p{N}]+(?:'[\p{L}\p{M}\p{N}]+)*/gu) ?? [];
}

const wakeAlternatives = 3;

function matchesWakePhrase(expected: string[], transcript: string): boolean {
  const heard = tokens(transcript);
  let offset = 0;
  // Only a configured Vauxr token accepts Chrome's common phonetic spellings.
  return expected.length > 0 && expected.every((word) => {
    if (word === heard[offset] || (word === "vauxr" && heard[offset] === "voxer")) {
      offset++;
      return true;
    }
    if (word === "vauxr" && heard[offset] === "vox" && heard[offset + 1] === "her") {
      offset += 2;
      return true;
    }
    return false;
  });
}

function biasWakePhrase(recognizer: LocalRecognizer, phrase: string): void {
  if (typeof globalThis === "undefined") return;
  const Phrase = (globalThis as typeof globalThis & {
    SpeechRecognitionPhrase?: new (phrase: string, boost: number) => object;
  }).SpeechRecognitionPhrase;
  if (!Phrase || !("phrases" in recognizer)) return;
  try { recognizer.phrases = [new Phrase(phrase, 5.0)]; }
  catch { /* Recognition still works on builds without contextual biasing. */ }
}

function speechApi(): LocalSpeechApi | undefined {
  if (typeof navigator === "undefined" || typeof globalThis === "undefined") return;
  // Chromium derivatives can expose available() without a local recognition backend.
  const brands = (navigator as Navigator & {
    userAgentData?: { brands: { brand: string }[] };
  }).userAgentData?.brands;
  if (!brands?.some(({ brand }) => brand === "Google Chrome")) return;
  const api = (globalThis as typeof globalThis & { SpeechRecognition?: LocalSpeechApi }).SpeechRecognition;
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

export interface InstallWakePackResult {
  installed: boolean;
  outcome: string;
}

/** Call directly from the install button to preserve Chrome's user activation. */
export async function installWakePack(): Promise<InstallWakePackResult> {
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
export function createLocalWakeWord(phrase: () => string = () => defaultWakePhrase): WakeWordAdapter {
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
      const configuredPhrase = phrase();
      const expected = tokens(configuredPhrase);
      const recognizer = new api();
      // Do not fall back to a prefixed or remote speech service.
      if (!("processLocally" in recognizer)) throw new Error("On-device wake word is unavailable. Use Action.");
      recognizer.lang = english;
      recognizer.processLocally = true;
      recognizer.continuous = true;
      recognizer.maxAlternatives = wakeAlternatives;
      if (expected.length) biasWakePhrase(recognizer, configuredPhrase);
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
            results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }>;
          };
          for (let index = speech.resultIndex; index < speech.results.length; index++) {
            const result = speech.results[index];
            if (!result.isFinal) continue;
            // Require a phrase at the start of the utterance, not inside a word or sentence.
            for (let rank = 0; rank < Math.min(result.length, wakeAlternatives); rank++) {
              if (matchesWakePhrase(expected, result[rank].transcript)) {
                onWake();
                return;
              }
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
