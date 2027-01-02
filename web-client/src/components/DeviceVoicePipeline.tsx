import AgentAvatar from "./AgentAvatar";
import Modal from "./Modal";
import { decodeSpeechView, encodeSpeechPatch } from "../browserVoice";
import LoadingIndicator from "./LoadingIndicator";
import VoiceSample, { type BrowserVoiceProps } from "./VoiceSample";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ownerFetch } from "../auth/api";
import { PipelineGraph } from "./AgentPipeline";
import LiveOutputGain, { type OutputGain } from "./LiveOutputGain";
import RefreshButton from "./RefreshButton";
import LocalityPill from "./LocalityPill";
import { localityLabel, type EndpointLocality } from "../locality";

type Backend = { id: string; kind: "stt" | "tts" | "realtime"; model: string; voices: string[]; readiness: string; locality?: EndpointLocality | null };
type Selection = { mode?: string | null; stt_backend?: string; tts_backend?: string; realtime_backend?: string; realtime_voice?: string; voices?: Record<string, string> };
type View = {
  defaults: Selection; overrides: Selection; backends: Backend[];
  effective: { stt_backend: string; tts_backend: string; voice_id: string } | null;
  voice?: { mode: "pipeline" | "live" | null; realtime_backend: string; realtime_voice: string };
  realtime?: { output_gain?: OutputGain };
  error?: string | null;
  policy: { assigned: boolean; agent_id: string; fallback_agent?: string; available_agent_ids?: string[]; agents: { id: string; name: string; avatar_url?: string; avatar_revision?: string }[]; available_modes: string[]; conflict?: string | null; chat_only?: boolean };
};

/** Device-only editor; writes are serialized and reads cannot replace newer edits. */
export default function DeviceVoicePipeline({ deviceId, onModeChange, transport, ...browserVoice }: BrowserVoiceProps & {
  deviceId: string; onModeChange: (mode: "pipeline" | "live" | null) => void; transport: ReactNode;
}) {
  const [data, setData] = useState<View | null>(null);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const pipelineTrigger = useRef<HTMLButtonElement>(null);
  const version = useRef(0);
  const writes = useRef(Promise.resolve());
  const mounted = useRef(true);
  const path = `/api/devices/${encodeURIComponent(deviceId)}/speech`;
  const request = useCallback(async (patch?: object) => {
    const response = await ownerFetch(path, { method: patch ? "PATCH" : "GET", headers: { "Content-Type": "application/json" }, ...(patch ? { body: JSON.stringify(encodeSpeechPatch(patch)) } : {}) });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "Unable to save voice configuration");
    if (!body.defaults || !body.policy || !Array.isArray(body.backends)) throw new Error("Invalid voice configuration response");
    return decodeSpeechView(body as View);
  }, [path]);
  const refresh = useCallback(async () => {
    const generation = ++version.current;
    setBusy(true);
    try { const next = await request(); if (mounted.current && generation === version.current) { setData(next); setError(""); } }
    catch (err) { if (mounted.current && generation === version.current) setError((err as Error).message); }
    finally { if (mounted.current && generation === version.current) setBusy(false); }
  }, [request]);
  useEffect(() => { mounted.current = true; void refresh(); return () => { mounted.current = false; ++version.current; }; }, [refresh]);
  useEffect(() => {
    const changed = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (detail?.source === "talk" && detail.deviceId === deviceId) void refresh();
    };
    window.addEventListener("speech-settings-changed", changed);
    return () => window.removeEventListener("speech-settings-changed", changed);
  }, [deviceId, refresh]);
  useEffect(() => { if (data) onModeChange(data.policy.chat_only ? null : data.voice?.mode || "pipeline"); }, [data, onModeChange]);
  function save(patch: object) {
    const generation = ++version.current;
    setBusy(true); setStatus("Saving…"); setError("");
    writes.current = writes.current.catch(() => {}).then(async () => {
      try {
        const next = await request(patch);
        if (mounted.current && generation === version.current) { setData(next); setStatus("Saved"); }
        window.dispatchEvent(new CustomEvent("speech-settings-changed", { detail: { source: "settings", scope: "device", deviceId } }));
      } catch (err) { if (mounted.current && generation === version.current) { setError((err as Error).message); setStatus("Changes not saved"); } }
      finally { if (mounted.current && generation === version.current) setBusy(false); }
    });
  }
  const mode = data?.voice?.mode || "pipeline";
  const stt = data?.backends.find(b => b.id === data.effective?.stt_backend);
  const tts = data?.backends.find(b => b.id === data.effective?.tts_backend);
  const realtime = data?.backends.find(b => b.id === data.voice?.realtime_backend);
  const gain = data?.realtime?.output_gain;
  const agent = data?.policy.agents.find(a => a.id === data.policy.agent_id);
  const selections = data?.policy.available_agent_ids ?? (data?.policy.assigned ? [data.policy.agent_id] : []);
  const selected = selections.filter(id => data?.policy.agents.some(a => a.id === id));
  const saveAgents = (ids: string[], preferred = data?.policy.agent_id) =>
    save({ available_agent_ids: ids, agent_id: preferred && ids.includes(preferred) ? preferred : ids[0] ?? null });
  function select(label: string, value: string, inherited: string | undefined, options: { value: string; label: string; locality?: EndpointLocality | null }[], onChange: (value: string) => void, activeLocality?: EndpointLocality | null) {
    const selectedOpt = options.find(option => option.value === value);
    const pillLocality = selectedOpt ? selectedOpt.locality : activeLocality;
    return <label className="device-field speech-field"><span className="field-label-row"><span>{label}</span><LocalityPill locality={pillLocality} /></span><select aria-label={label} value={value} onChange={event => onChange(event.target.value)}><option value="">Use agent default{inherited ? ` (${inherited})` : ""}</option>{options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select></label>;
  }
  const backendOptions = (kind: string) => (data?.backends || []).filter(b => b.kind === kind).map(b => {
    const loc = localityLabel(b.locality);
    return { value: b.id, label: loc ? `${b.id} · ${b.model} · ${loc} · ${b.readiness}` : `${b.id} · ${b.model} · ${b.readiness}`, locality: b.locality };
  });
  return <section className="device-section device-assignment" aria-label="Available agents">
    <div className="device-section-heading"><h3>Available agents</h3><span role="status">{status}</span><RefreshButton label="Refresh device voice configuration" busy={busy} onClick={() => void refresh()} /></div>
    {!data && !error && <LoadingIndicator label="Loading voice configuration"/>}
    {error && !expanded && <p role="alert">{error}</p>}
    {data && <>
      {data.policy.agents.length > 0 ? <div className="device-agent-tiles">
        {data.policy.agents.map(a => {
          const checked = selected.includes(a.id);
          return <div key={a.id} className="device-agent-tile" data-selected={checked}>
            <label>
              <input type="checkbox" checked={checked} disabled={busy} onChange={() =>
                saveAgents(checked ? selected.filter(id => id !== a.id) : [...selected, a.id])} />
              <AgentAvatar url={a.avatar_url} revision={a.avatar_revision} />
              <span>{a.name}</span>
            </label>
            <div className="device-agent-tile-footer">{checked && selected.length > 1 && <button className="neutral-action focus-ring" type="button"
              aria-label={`Default: ${a.name}`} aria-pressed={a.id === data.policy.agent_id}
              disabled={busy} onClick={() => saveAgents(selected, a.id)}>Default</button>}</div>
          </div>;
        })}
      </div> : <p className="device-muted">No agents are available.</p>}
      <p className="device-muted device-agent-fallback" data-visible={!selected.length && !data.policy.assigned}>
        Using server default ({data.policy.fallback_agent || "none"}).
      </p>
      {selections.some(id => !selected.includes(id)) && <button className="neutral-action" type="button" disabled={busy}
        onClick={() => saveAgents(selected)}>Remove unavailable agents</button>}
      {!expanded && data.policy.conflict && <p role="alert">{data.policy.conflict}</p>}
      {!expanded && data.error && <p role="alert">{data.error}</p>}
      <div className="device-pipeline-subsection">
        <h4>Voice pipeline</h4>
        <p className="device-muted">{Object.keys(data.overrides).length ? "This device has custom voice settings." : "Using the assigned agent’s voice defaults."}</p>
        <button ref={pipelineTrigger} type="button" aria-haspopup="dialog" onClick={() => setExpanded(true)}>Override agent voice pipeline defaults</button>
        {expanded && <Modal title="Voice pipeline" className="device-pipeline-modal" returnFocus={pipelineTrigger} onClose={() => setExpanded(false)}>
          {error && <p role="alert">{error}</p>}
          {data.policy.conflict && <p role="alert">{data.policy.conflict}</p>}
          {data.error && <p role="alert">{data.error}</p>}
          <fieldset disabled={busy} className="device-voice-overrides">
          {data.policy.chat_only ? <p>Chat-only agent. Select a voice-enabled agent to use this device’s microphone and speaker.</p> : <>
            <PipelineGraph ttsIcon={<VoiceSample {...browserVoice} backend={tts} voice={data.effective?.voice_id || ""} mode={mode}/>} mode={mode} agentName={agent?.name || data.policy.fallback_agent || "Agent"} stt={data.effective?.stt_backend} tts={data.effective?.tts_backend} realtime={data.voice?.realtime_backend} sttLocality={stt?.locality} ttsLocality={tts?.locality} realtimeLocality={realtime?.locality} />
            {data.effective && mode !== "live" && <p className="device-muted">Effective: {data.effective.stt_backend} / {data.effective.tts_backend} / {data.effective.voice_id}</p>}
            <div className="device-provider-grid">
              {transport}
              {select("Voice mode", data.overrides.mode || "", data.defaults.mode === "live" ? "Live" : "Pipeline", [...new Set([...data.policy.available_modes, ...(data.overrides.mode ? [data.overrides.mode] : [])])].map(value => ({value, label: value === "live" ? "Live" : "Pipeline"})), value => save({ mode: value || null }))}
            </div>
            <div className="device-provider-grid">
              {mode === "live" ? <>
                {select("Realtime provider / model", data.overrides.realtime_backend || "", data.defaults.realtime_backend, backendOptions("realtime"), value => save({ realtime_backend: value || null, realtime_voice: value ? data.backends.find(b => b.id === value)?.voices[0] : null }), realtime?.locality)}
                {select("Realtime voice", data.overrides.realtime_voice || "", data.defaults.realtime_voice, (realtime?.voices || []).map(value => ({value, label:value})), value => save({ realtime_voice:value || null }))}
              </> : <>
                {(["stt", "tts"] as const).map(kind => <div key={kind}>{select(`${kind.toUpperCase()} backend`, data.overrides[`${kind}_backend`] || "", data.defaults[`${kind}_backend`], backendOptions(kind), value => save({ [`${kind}_backend`]: value || null }), kind === "stt" ? stt?.locality : tts?.locality)}</div>)}
                {tts && select("Voice", data.overrides.voices?.[tts.id] || "", data.defaults.voices?.[tts.id] || tts.voices[0], tts.voices.map(value => ({value, label:value})), value => save({voices:{[tts.id]:value || null}}))}
              </>}
            </div>
            {mode === "live" && gain && <LiveOutputGain
              key={`${deviceId}:${gain.override_db}:${gain.effective_db}`}
              gain={gain} onSave={realtime_output_gain_db => save({ realtime_output_gain_db })} />}
          </>}
          <div className="device-pipeline-actions">
            <button type="button" onClick={() => save({reset:true})}>Reset voice overrides</button>
            <span role="status">{status}</span>
          </div>
          <p className="device-muted">Pipeline selections save automatically. Stop voice before changing agents or modes; reconnect for transport and provider changes.</p>
        </fieldset></Modal>}
      </div>
    </>}
  </section>;
}
