import { useEffect, useRef, useState } from "react";
import type { VauxrClient } from "@vauxr/sdk";
import { installWakePack, supportsLocalWake, WakePackNeeded } from "./localWakeWord";

/** Bind SDK wake detection to UI eligibility; Chrome owns speech-pack downloads. */
export function useBrowserWake(client: VauxrClient, eligible: boolean, phrase: string, onWake: () => void, onInstallLog: (message: string) => void) {
  const wake = useRef(onWake);
  wake.current = onWake;
  const [state, setState] = useState<{ armed?: boolean; message?: string; pack?: WakePackNeeded }>({});
  const [installing, setInstalling] = useState(false);
  const [installError, setInstallError] = useState("");
  // Guard duplicate installs before React can commit the disabled button.
  const inFlight = useRef(false);

  const install = async () => {
    if (!eligible || !state.pack || inFlight.current) return;
    inFlight.current = true;
    setInstalling(true);
    setInstallError("");
    try {
      // Keep install() in the click stack; an availability check before it can lose activation.
      const { installed, outcome } = await installWakePack();
      onInstallLog(`English speech pack: ${outcome}`);
      if (!installed)
        setInstallError(`Chrome did not install the English speech pack (${outcome}). Try again or use Action.`);
    } catch (error) {
      const outcome = `install() rejected: ${String(error)}`;
      onInstallLog(`English speech pack: ${outcome}`);
      setInstallError(`Chrome could not install the English speech pack (${outcome}). Try again or use Action.`);
    } finally {
      inFlight.current = false;
      setInstalling(false);
    }
  };

  useEffect(() => {
    if (installing) return;
    setState({});
    if (!eligible) return;
    let current = true;
    let failed = false;
    const fail = (error: unknown) => {
      if (!current) return;
      failed = true;
      if (error instanceof WakePackNeeded) setState({ pack: error });
      else setState({ message: error instanceof Error ? error.message : "Wake word unavailable. Use Action." });
    };
    void client.armWake(() => {
      if (!current) return;
      setState({});
      wake.current();
    }, fail).then(() => {
      if (current && !failed) setState({ armed: true, message: `On-device wake word ready · Say “${phrase}”` });
    }, fail);
    // Chrome owns the download and exposes no abort; only the current eligible effect may arm.
    return () => { current = false; client.disarmWake(); };
  }, [client, eligible, installing, phrase]);

  return {
    armed: eligible && !installing && !!state.armed,
    message: eligible ? (!state.armed && installError || state.message) : undefined,
    settingsSupported: supportsLocalWake(),
    settingsAvailable: eligible,
    pack: installing || (eligible && state.pack) ? {
      downloading: installing || !!state.pack?.downloading,
      installing,
      error: installError,
      install,
    } : undefined,
  };
}
