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
  SocketOptions,
} from "./createSocket.js";
export { createRealtime } from "./createRealtime.js";
export type { Control } from "./createRealtime.js";
export { observePlayback, realtimeDiagnostics } from "./realtimeDiagnostics.js";
export type { MicTelemetry } from "./livePreroll.js";
export {
  DEFAULT_SEGMENTER_MAX_DURATION_MS,
  DEFAULT_SEGMENTER_ONSET_MS,
  DEFAULT_SEGMENTER_PRE_ROLL_MS,
  DEFAULT_SEGMENTER_RMS_THRESHOLD,
  DEFAULT_SEGMENTER_SAMPLE_RATE,
  DEFAULT_SEGMENTER_SILENCE_MS,
  SpeechSegmenter,
} from "./speechSegmenter.js";
export type { SpeechSegmenterOptions } from "./speechSegmenter.js";
export {
  ABORT_MESSAGE,
  DEFAULT_FOLLOW_UP_WINDOW_MS,
  createFollowUpWindow,
} from "./voiceProtocol.js";
export type { FollowUpWindow } from "./voiceProtocol.js";
export {
  WakePackNeeded,
  createLocalWakeWord,
  defaultWakePhrase,
  installWakePack,
  loadWakePhrase,
  normalizeWakePhrase,
  saveWakePhrase,
  supportsLocalWake,
  wakePhraseLimit,
} from "./localWakeWord.js";
export type { InstallWakePackResult } from "./localWakeWord.js";
export {
  createIdentifiedHumanTracker,
  parseIdentifiedHumanControl,
} from "./identifiedHuman.js";
export type {
  IdentifiedHuman,
  IdentifiedHumanControlMessage,
  IdentifiedHumanState,
  IdentifiedHumanTracker,
  ParsedIdentifiedHuman,
} from "./identifiedHuman.js";
export {
  ENROLL_SAMPLE_RATE,
  bytesToBase64,
  downsampleTo16k,
  encodePcm16ToWavBase64,
  encodeWavBytes,
} from "./wavEncoder.js";
export {
  MIC_HISTORY_MS,
  createMicHistory,
} from "./micHistory.js";
export type {
  MicHistory,
  MicHistoryPoint,
  MicHistorySnapshot,
} from "./micHistory.js";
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
