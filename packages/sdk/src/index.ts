export { VauxrClient, VauxrState } from "./client.js";
export type { VauxrClientOptions, VauxrMode, DeviceGesture } from "./client.js";
export type { AudioAdapter, AudioCaptureOptions, AudioCue, WakeWordAdapter } from "./adapters.js";
export { createWebAudioAdapter } from "./createWebAudioAdapter.js";
export type { WebAudioAdapter, WebAudioAdapterOptions, WebAudioPlaybackSession } from "./createWebAudioAdapter.js";
export { createSocket } from "./createSocket.js";
export type {
  ChatReply,
  ClientActionDeclaration,
  ClientActionDefinition,
  ClientActionHandler,
  ClientActionResultPayload,
  ConnectionState,
  LogEntry,
  SendTextOptions,
  UseWebSocketOpts,
} from "./createSocket.js";
export { createRealtime } from "./createRealtime.js";
export type { Control } from "./createRealtime.js";
export { observePlayback, realtimeDiagnostics } from "./realtimeDiagnostics.js";
export type { MicTelemetry } from "./livePreroll.js";
export {
  createBrowserCredentialStore,
  createMemoryCredentialStore,
} from "./credentialStore.js";
export type {
  BrowserCredentialStoreOptions,
  CredentialStore,
  DeviceIdentity,
} from "./credentialStore.js";
export {
  DEVICE_REVOKED_CLOSE_CODE,
  ENROLLMENT_TRANSCRIPT_FIELDS,
  EnrollmentError,
  approveEnrollment,
  buildEnrollmentTranscript,
  bytesToHex,
  cancelEnrollment,
  checkEnrollmentStatus,
  createEnrollmentPost,
  createRevocationHandler,
  enrollDevice,
  generateDeviceKeyPair,
  handleDeviceRevocation,
  initiateEnrollment,
  isRevocationCloseCode,
  proveEnrollment,
  recoverPendingEnrollment,
  redeemEnrollment,
  requestEnrollment,
  signEnrollmentTranscript,
  validateEnrollmentChallenge,
  validateRedeemResponse,
} from "./enrollment.js";
export type {
  ApprovalPrompt,
  ChallengeValidationExpected,
  EnrollDeviceOptions,
  EnrollmentAction,
  EnrollmentChallenge,
  EnrollmentKind,
  EnrollmentPostFn,
  EnrollmentProofResponse,
  EnrollmentRedeemResponse,
  EnrollmentStatus,
  EnrollmentStatusResponse,
  GeneratedDeviceKeyPair,
  HandleRevocationOptions,
  RevocationEvent,
  RevocationResult,
} from "./enrollment.js";
