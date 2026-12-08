import { realtimeDiagnostics } from "@vauxr/sdk";
export { observePlayback, realtimeDiagnostics } from "@vauxr/sdk";
declare global { interface Window { vauxrRealtimeDiagnostics: typeof realtimeDiagnostics } }
window.vauxrRealtimeDiagnostics = realtimeDiagnostics;
