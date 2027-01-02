import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import CloseButton from "./CloseButton";
import { createPortal } from "react-dom";
import AgentPipeline, { type PipelineTargetNode } from "./AgentPipeline";
import RefreshButton from "./RefreshButton";
import { ownerFetch, jsonResponse } from "../auth/api";
import type { AgentTargetOption, SettingField } from "./PluginSchemaForm";
import type { Backend, Defaults, Policy } from "./SpeechSettings";
import LocalityPill from "./LocalityPill";
import { resolveLocality, type EndpointLocality } from "../locality";

type EntityKind = "stt" | "tts" | "realtime" | "agent" | "target";
type ModelEntry = {id: string; kind: "llm" | "stt" | "tts" | "live"; voices?: string[]};
type Profile = {id: string; name: string; provider: string; endpoint?: string; model?: string; models?: ModelEntry[]; locality?: EndpointLocality | null};
type Spec = {id: string; protocol: string};
type Runtime = {profile_id?: string; provider?: string; model?: string};
type InstanceSettingsData = {
  fields?: SettingField[];
  values?: Record<string, string | number | boolean>;
  options?: {
    agent_targets?: AgentTargetOption[];
  };
};
const COMPATIBLE_PROTOCOLS = new Set(["ollama", "openai"]);
const COMPATIBLE_PROVIDERS = new Set(["ollama", "openai", "openrouter", "openai-compatible"]);
const isCompatibleProvider = (provider: string, specs: Spec[]) => {
  const spec = specs.find(item => item.id === provider);
  return spec ? COMPATIBLE_PROTOCOLS.has(spec.protocol) : COMPATIBLE_PROVIDERS.has(provider);
};

function Choices({label, value, options, onChange}: {label: string; value: string; options: {value: string; label: string; detail?: string; locality?: EndpointLocality | null; disabled?: boolean}[]; onChange: (value: string, viaKeyboard: boolean) => void}) {
  const name = useId();
  const arrowNavRef = useRef(false);
  return <fieldset className="pipeline-choices"><legend>{label}</legend>
    {!options.length && <p>No configured choices available.</p>}
    {options.map(option => <label className="pipeline-choice" key={option.value} onPointerDown={() => { arrowNavRef.current = false; }}>
      <input
        type="radio"
        name={name}
        value={option.value}
        checked={value === option.value}
        disabled={option.disabled}
        onKeyDown={event => {
          if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)) {
            arrowNavRef.current = true;
          }
        }}
        onChange={() => {
          const viaKeyboard = arrowNavRef.current;
          arrowNavRef.current = false;
          onChange(option.value, viaKeyboard);
        }}
      />
      <span><span className="pipeline-choice-head"><strong>{option.label}</strong><LocalityPill locality={option.locality} /></span>{option.detail && <small>{option.detail}</small>}</span>
    </label>)}
  </fieldset>;
}

/** Stay inside the native modal's top layer; a body portal would become inert. */
function EntityPopover({anchor, title, closing, children, onClose, onExited}: {anchor: HTMLButtonElement; title: string; closing: boolean; children: ReactNode; onClose: () => void; onExited: () => void}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const close = useRef(onClose); close.current = onClose;
  const exited = useRef(onExited); exited.current = onExited;
  useLayoutEffect(() => {
    const node = ref.current!;
    const place = () => {
      const rect = anchor.getBoundingClientRect();
      const width = Math.min(340, window.innerWidth - 24);
      node.style.width = `${width}px`;
      node.style.left = `${Math.max(12, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 12))}px`;
      const height = node.offsetHeight || node.getBoundingClientRect().height;
      node.style.top = `${Math.max(12, Math.min(rect.bottom + 8, window.innerHeight - height - 12))}px`;
    };
    place();
    const resize = new ResizeObserver(place); resize.observe(node);
    if (!closing) {
      (node.querySelector<HTMLInputElement>('input:checked:not(:disabled)') || node.querySelector<HTMLButtonElement>('button'))?.focus();
    }
    const outside = (event: PointerEvent) => { if (!closing && !node.contains(event.target as Node) && !anchor.contains(event.target as Node)) close.current(); };
    const keydown = (event: KeyboardEvent) => {
      if (closing) return;
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close.current(); anchor.focus(); }
      if (event.key !== "Tab") return;
      event.stopPropagation();
      const all = Array.from(node.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), [tabindex="0"]')).filter(el => el.getClientRects().length);
      // Native radio groups contribute only their selected (or first) radio to Tab order.
      const focusable = all.filter(el => !(el instanceof HTMLInputElement) || el.type !== "radio" || el.checked || !all.some(other => other instanceof HTMLInputElement && other.name === el.name && other.checked) && all.find(other => other instanceof HTMLInputElement && other.name === el.name) === el);
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (!node.contains(document.activeElement)) { event.preventDefault(); (event.shiftKey ? last : first)?.focus(); }
      else if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    };
    document.addEventListener("keydown", keydown, true);
    document.addEventListener("pointerdown", outside, true);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => { resize.disconnect(); document.removeEventListener("keydown", keydown, true); document.removeEventListener("pointerdown", outside, true); window.removeEventListener("resize", place); window.removeEventListener("scroll", place, true); };
  }, [anchor, closing]);
  useEffect(() => {
    if (!closing) return;
    const node = ref.current;
    const reduced = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const duration = node ? parseFloat(getComputedStyle(node).animationDuration || "0") : 0;
    if (reduced || !duration) {
      exited.current();
      return;
    }
    const timer = window.setTimeout(() => exited.current(), 160);
    return () => window.clearTimeout(timer);
  }, [closing]);
  return createPortal(<div
    ref={ref}
    role={closing ? undefined : "dialog"}
    aria-label={closing ? undefined : title}
    aria-labelledby={closing ? undefined : titleId}
    aria-hidden={closing || undefined}
    data-state={closing ? "closing" : "open"}
    className="pipeline-popover"
    onAnimationEnd={event => {
      if (closing && event.target === ref.current) exited.current();
    }}
  >
    <header><h4 id={titleId}>{title}</h4><CloseButton label="Close entity settings" onClick={() => { onClose(); anchor.focus(); }} /></header>
    {children}
  </div>, anchor.closest("dialog") || document.body);
}

export default function AgentPipelineEditor({agentId, agentType, pluginId, instanceSettingsSchema, agentName, policy, defaults, backends, busy, mode, onModeChange, onDraft, onSave, onRefresh, preview, hasProviderDraft, saved, onSaved}: {
  onSaved?: () => void;
  hasProviderDraft: boolean; saved: string;
  agentId: string; agentType?: string; pluginId?: string; instanceSettingsSchema?: SettingField[]; agentName: string; policy: Policy; defaults: Defaults; backends: Backend[]; busy: boolean; mode: string;
  onModeChange: (mode: string) => void; onDraft: (patch: Partial<Defaults>) => void; onSave: (patch: object) => Promise<boolean | undefined>; onRefresh: () => void; preview: ReactNode;
}) {
  const id = useId();
  const [enabled, setEnabled] = useState(policy.enabled_modes);
  const [defaultMode, setDefaultMode] = useState(policy.default_mode);
  const [open, setOpen] = useState<{kind: EntityKind; anchor: HTMLButtonElement; fieldKey?: string} | null>(null);
  const [closingPopover, setClosingPopover] = useState(false);
  const openPopover = (next: {kind: EntityKind; anchor: HTMLButtonElement; fieldKey?: string}) => {
    setClosingPopover(false);
    setOpen(next);
  };
  const closePopover = (restoreFocus = false) => {
    if (!open) return;
    if (restoreFocus) open.anchor.focus();
    setClosingPopover(true);
  };
  const finishClosePopover = () => {
    setClosingPopover(false);
    setOpen(null);
  };
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [providerSpecs, setProviderSpecs] = useState<Spec[]>([]);
  const [runtime, setRuntime] = useState<Runtime | null>(null);
  const [profileDraft, setProfileDraft] = useState<string | null>(null);
  const [runtimeError, setRuntimeError] = useState("");
  const [runtimeLoading, setRuntimeLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [instanceSettings, setInstanceSettings] = useState<InstanceSettingsData | null>(null);
  const [targetSaving, setTargetSaving] = useState(false);
  const [targetError, setTargetError] = useState("");
  const effectivePluginId = pluginId || agentType || "";
  const targetFields = (instanceSettings?.fields ?? instanceSettingsSchema ?? []).filter(
    field => field.type === "agent_target",
  );
  const hasTargetFields = targetFields.length > 0 && Boolean(effectivePluginId);
  const instanceSettingsPath = effectivePluginId
    ? `/api/plugins/${encodeURIComponent(effectivePluginId)}/instances/${encodeURIComponent(agentId)}/settings`
    : "";
  const dirty = hasProviderDraft || profileDraft !== null || JSON.stringify(enabled) !== JSON.stringify(policy.enabled_modes) || defaultMode !== policy.default_mode;
  const local = Boolean(agentType) && !["openclaw", "openclaw-direct"].includes(agentType || "");
  const runtimePath = `/api/agents/${encodeURIComponent(agentId)}/runtime`;
  useEffect(() => { setEnabled(policy.enabled_modes); setDefaultMode(policy.default_mode); }, [policy]);
  useEffect(() => {
    if (!hasTargetFields || !instanceSettingsPath) {
      setInstanceSettings(null);
      return;
    }
    const control = new AbortController();
    setTargetError("");
    ownerFetch(instanceSettingsPath, {signal: control.signal})
      .then(jsonResponse)
      .then((data: InstanceSettingsData) => {
        if (!control.signal.aborted) setInstanceSettings(data);
      })
      .catch(err => {
        if (!control.signal.aborted) setTargetError(err instanceof Error ? err.message : "Target agent settings unavailable.");
      });
    return () => control.abort();
  }, [hasTargetFields, instanceSettingsPath]);
  useEffect(() => {
    if (open?.kind !== "agent" || !local) return;
    const control = new AbortController();
    setRuntimeLoading(true); setRuntimeError("");
    Promise.all([ownerFetch("/api/settings/providers", {signal: control.signal}).then(jsonResponse), ownerFetch(runtimePath, {signal: control.signal}).then(jsonResponse)])
      .then(([settings, current]) => { if (!control.signal.aborted) { setProfiles(settings.profiles || []); setProviderSpecs(settings.provider_specs || []); setRuntime(current); } })
      .catch(err => { if (!control.signal.aborted) setRuntimeError(err instanceof Error ? err.message : "Model choices unavailable."); })
      .finally(() => { if (!control.signal.aborted) setRuntimeLoading(false); });
    return () => control.abort();
  }, [open?.kind, local, runtimePath]);
  const availableTargets = (instanceSettings?.options?.agent_targets ?? []).filter(target => target.id !== agentId);
  const targetNodes: PipelineTargetNode[] = targetFields.map(field => {
    const rawValue = instanceSettings?.values?.[field.key];
    const targetId = typeof rawValue === "string" ? rawValue.trim() : "";
    const resolvedName = targetId
      ? availableTargets.find(t => t.id === targetId)?.name || targetId
      : "Not configured";
    return {
      fieldKey: field.key,
      fieldLabel: field.label,
      targetName: resolvedName,
    };
  });
  async function saveTargetSelection(fieldKey: string, value: string) {
    if (!instanceSettingsPath) return;
    setTargetSaving(true);
    setTargetError("");
    try {
      const updated = (await jsonResponse(
        await ownerFetch(instanceSettingsPath, {
          method: "PUT",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({values: {[fieldKey]: value}, secrets: {}, clear_secrets: []}),
        }),
      )) as InstanceSettingsData;
      setInstanceSettings(updated);
    } catch (err) {
      setTargetError(err instanceof Error ? err.message : "Unable to save target agent.");
    } finally {
      setTargetSaving(false);
    }
  }
  const toggleEnabled = () => {
    const next = enabled.includes(mode) ? enabled.filter(item => item !== mode) : [...enabled, mode];
    setEnabled(next);
    if (!next.includes(defaultMode || "")) setDefaultMode(next[0] || null);
  };
  const chooseBackend = (kind: Backend["kind"], value: string, viaKeyboard = false) => {
    const currentId = kind === "realtime" ? defaults.realtime_backend : kind === "tts" ? defaults.tts_backend : defaults.stt_backend;
    const backend = backends.find(item => item.id === value);
    onDraft(kind === "realtime" ? {realtime_backend: value, realtime_voice: backend?.voices[0] || ""} : {[`${kind}_backend`]: value});
    if (!viaKeyboard && value !== currentId) {
      const hasMultipleVoices = (kind === "tts" || kind === "realtime") && (backend?.voices.length ?? 0) > 1;
      if (!hasMultipleVoices) closePopover(true);
    }
  };
  const selected = open?.kind === "agent" || open?.kind === "target" ? undefined : backends.find(item => item.id === (open?.kind === "realtime" ? defaults.realtime_backend : open?.kind === "tts" ? defaults.tts_backend : defaults.stt_backend));
  const voice = open?.kind === "realtime" ? defaults.realtime_voice || "" : selected ? defaults.voices[selected.id] || selected.voices[0] || "" : "";
  const activeTargetField = open?.kind === "target" ? targetFields.find(f => f.key === open.fieldKey) : undefined;
  const popoverTitle = open?.kind === "target"
    ? `${activeTargetField?.label || "Target agent"} settings`
    : open
      ? `${({stt: "Speech To Text", tts: "Text To Speech", realtime: "Realtime Provider", agent: agentName})[open.kind]} settings`
      : "";
  async function save() {
    setSaving(true); setRuntimeError(""); finishClosePopover();
    let runtimeSaved = false;
    try {
      if (profileDraft !== null) {
        await jsonResponse(await ownerFetch(runtimePath, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({profile_id: profileDraft})}));
        runtimeSaved = true;
      }
      if (await onSave({enabled_modes: enabled, default_mode: enabled.length ? defaultMode : null})) {
        setProfileDraft(null);
        onSaved?.();
      } else if (runtimeSaved) setRuntimeError("The agent model profile was saved, but voice settings were not. Your voice edits are retained; retry Save pipeline configuration.");
    } catch (err) { setRuntimeError(`Agent model profile was not saved. Voice edits are retained. ${err instanceof Error ? err.message : "Try again."}`); }
    finally { setSaving(false); }
  }
  return <div className="agent-pipeline-editor" aria-busy={saving || busy}>
    <div className="pipeline-editor-toolbar"><div role="tablist" aria-label="Configure mode providers" className="pipeline-tabs">
      {policy.integration_modes.map((item, index, modes) => <button type="button" key={item} role="tab" id={`${id}-${item}`} aria-controls={`${id}-panel`} aria-selected={mode === item} tabIndex={mode === item ? 0 : -1} disabled={busy || saving} onClick={() => { finishClosePopover(); onModeChange(item); }} onKeyDown={event => {
        const next = event.key === "Home" ? 0 : event.key === "End" ? modes.length - 1 : event.key === "ArrowRight" ? (index + 1) % modes.length : event.key === "ArrowLeft" ? (index + modes.length - 1) % modes.length : -1;
        if (next >= 0) { event.preventDefault(); finishClosePopover(); onModeChange(modes[next]); document.getElementById(`${id}-${modes[next]}`)?.focus(); }
      }}>{item === "live" ? "Live" : "Pipeline"}{enabled.includes(item) && defaultMode === item && <svg className="pipeline-default-check" aria-hidden="true" viewBox="0 0 20 20"><path d="m4 10 4 4 8-8" fill="none" stroke="currentColor" strokeWidth="2"/></svg>}</button>)}
    </div><RefreshButton label="Discard pipeline edits and refresh" busy={busy || saving} onClick={() => { setProfileDraft(null); finishClosePopover(); onRefresh(); }}/></div>
    <fieldset disabled={busy || saving} className="pipeline-editor-content" role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-${mode}`}>
      <AgentPipeline ttsIcon={preview} mode={mode} agentName={agentName} stt={defaults.stt_backend} tts={defaults.tts_backend} realtime={defaults.realtime_backend}
        sttLocality={backends.find(item => item.id === defaults.stt_backend)?.locality}
        ttsLocality={backends.find(item => item.id === defaults.tts_backend)?.locality}
        realtimeLocality={backends.find(item => item.id === defaults.realtime_backend)?.locality}
        agentLocality={(() => {
          const activeProfileId = profileDraft ?? runtime?.profile_id;
          const baseId = activeProfileId ? activeProfileId.split(":", 1)[0] : "";
          const activeProfile = baseId ? profiles.find(p => p.id === baseId) : undefined;
          return activeProfile ? resolveLocality(activeProfile.locality, activeProfile.endpoint) : undefined;
        })()}
        targetNodes={hasTargetFields ? targetNodes : undefined}
        enabled={enabled.includes(mode)} isDefault={defaultMode === mode} onToggleEnabled={toggleEnabled} onSetDefault={() => setDefaultMode(mode)}
        onEdit={(kind, anchor) => openPopover({kind, anchor})} onEditAgent={event => openPopover({kind: "agent", anchor: event.currentTarget})}
        onEditTarget={hasTargetFields ? (fieldKey, anchor) => openPopover({kind: "target", fieldKey, anchor}) : undefined}/>
    </fieldset>
    {!enabled.length && <p role="status">Chat-only · No voice modes enabled.</p>}
    {runtimeError && <p role="alert">{runtimeError}</p>}
    {targetError && <p role="alert">{targetError}</p>}
    {dirty ? <p role="status">Unsaved pipeline changes.</p> : saved && <p role="status">{saved}</p>}
    {saving && <p role="status">Saving pipeline configuration…</p>}
    <footer className="pipeline-save modal-actions"><button type="button" className="button-primary" disabled={busy || saving || !!enabled.length && !enabled.includes(defaultMode || "")} onClick={() => void save()}>{saving ? "Saving…" : "Save pipeline configuration"}</button></footer>
    {open && <EntityPopover anchor={open.anchor} title={popoverTitle} closing={closingPopover} onClose={closePopover} onExited={finishClosePopover}>
      {open.kind === "target" && activeTargetField ? <>
        {targetSaving && <p role="status">Saving target agent…</p>}
        {targetError && <p role="alert">{targetError}</p>}
        <Choices
          label={activeTargetField.label}
          value={String(instanceSettings?.values?.[activeTargetField.key] ?? "")}
          options={[
            ...(!activeTargetField.required ? [{value: "", label: "Not configured", detail: "Clear target agent", disabled: targetSaving}] : []),
            ...availableTargets.map(target => ({
              value: target.id,
              label: target.name,
              detail: target.kind === "connector" ? "Connector" : "Agent",
              disabled: targetSaving,
            })),
          ]}
          onChange={(value, viaKeyboard) => {
            const currentValue = String(instanceSettings?.values?.[activeTargetField.key] ?? "");
            void saveTargetSelection(activeTargetField.key, value);
            if (!viaKeyboard && value !== currentValue) closePopover(true);
          }}
        />
      </> : open.kind === "agent" ? !local ? <p>This agent’s model is managed by its enrolled integration. Model choices are configured there.</p> : <>
        {runtimeLoading && <p role="status">Loading model profiles…</p>}
        {runtimeError && <p role="alert">{runtimeError}</p>}
        {!runtimeLoading && runtime && <Choices label="Agent model profile" value={profileDraft ?? runtime.profile_id ?? ""} options={[
          ...(!runtime.profile_id ? [{value: "", label: runtime.model || "Current runtime", detail: "Keep current runtime configuration"}] : []),
          ...profiles.flatMap(profile => {
            const compatible = isCompatibleProvider(profile.provider, providerSpecs);
            const locality = resolveLocality(profile.locality, profile.endpoint);
            const llmModels = Array.isArray(profile.models)
              ? profile.models.filter(m => m.kind === "llm")
              : profile.model
                ? [{id: profile.model, kind: "llm" as const}]
                : [];
            if (!llmModels.length) return [];
            if (llmModels.length === 1 && llmModels[0].id === profile.model) {
              return [{
                value: profile.id,
                label: profile.name,
                locality,
                detail: `${profile.provider} · ${llmModels[0].id}${compatible ? "" : " · Unsupported for this agent"}`,
                disabled: !compatible,
              }];
            }
            return llmModels.map(m => ({
              value: `${profile.id}:${m.id}`,
              label: m.id,
              locality,
              detail: `${profile.name} · ${profile.provider}${compatible ? "" : " · Unsupported for this agent"}`,
              disabled: !compatible,
            }));
          }),
        ]} onChange={(value, viaKeyboard) => {
          const currentValue = profileDraft ?? runtime.profile_id ?? "";
          setProfileDraft(value || null);
          if (!viaKeyboard && value !== currentValue) closePopover(true);
        }}/>}
      </> : <>
        <Choices label={open.kind === "realtime" ? "Realtime provider / model" : `${open.kind.toUpperCase()} backend`} value={selected?.id || ""} options={backends.filter(item => item.kind === open.kind).map(item => ({value: item.id, label: item.provider_name ? item.model : item.id, locality: item.locality, detail: item.provider_name ? `${item.provider_name} · ${item.readiness}` : `${item.model} · ${item.readiness}`}))} onChange={(value, viaKeyboard) => chooseBackend(open.kind as Backend["kind"], value, viaKeyboard)}/>
        {(open.kind === "tts" || open.kind === "realtime") && <Choices label={open.kind === "tts" ? "Voice" : "Realtime voice"} value={voice} options={(selected?.voices || []).map(value => ({value, label: value}))} onChange={(value, viaKeyboard) => {
          onDraft(open.kind === "realtime" ? {realtime_voice: value} : {voices: {[selected!.id]: value}});
          if (!viaKeyboard && value !== voice) closePopover(true);
        }}/>}
        {open.kind === "realtime" && <p>Voice samples are available for Pipeline text-to-speech providers only.</p>}
      </>}
    </EntityPopover>}
  </div>;
}
