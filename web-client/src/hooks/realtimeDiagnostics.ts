import { realtimeDiagnostics } from "@vauxr/client";
export { observePlayback, realtimeDiagnostics } from "@vauxr/client";
declare global { interface Window { vauxrRealtimeDiagnostics: typeof realtimeDiagnostics } }
window.vauxrRealtimeDiagnostics = realtimeDiagnostics;
