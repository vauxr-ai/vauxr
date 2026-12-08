import { useEffect, useRef, useState } from "react";
import type { VauxrClient } from "@vauxr/client";
import { installWakePack, supportsLocalWake, WakePackNeeded } from "./localWakeWord";

export function useBrowserWake(client: VauxrClient, eligible: boolean, phrase: string, onWake: () => void) {
  const wake = useRef(onWake);
  wake.current = onWake;
  const [state, setState] = useState<{ armed?: boolean; message?: string; pack?: WakePackNeeded }>({});
  const [installing, setInstalling] = useState(false);
  const [installError, setInstallError] = useState("");
  const inFlight = useRef(false);

  const install = async () => {
    if (!eligible || !state.pack || inFlight.current) return;
    inFlight.current = true;
    setInstalling(true);
    setInstallError("");
    try {
      if (await installWakePack().catch(() => false)) return;
      setInstallError("Chrome did not install the English speech pack. Try again or use Action.");
    } finally {
      inFlight.current = false;
      setInstalling(false);
    }
  };

  useEffect(() => {
    setState({});
    if (!eligible || installing) return;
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
    armed: eligible && !!state.armed,
    message: eligible ? (!state.armed && installError || state.message) : undefined,
    showSettings: eligible && supportsLocalWake(),
    pack: eligible && (state.pack || installing) ? {
      downloading: installing || !!state.pack?.downloading,
      installing,
      error: installError,
      install,
    } : undefined,
  };
}
