import { WakePhrase } from "./EmulatorWake";
import { loadWakePhrase, saveWakePhrase } from "@vauxr/sdk";
import { ownerFetch } from "../auth/api";
import AgentInstanceSettings from "./AgentInstanceSettings";
import SupportSettings from "./SupportSettings";
import IntegrationMetadata from "./IntegrationMetadata";
import { useEffect, useState, useRef, useId } from "react";
import { useAgents, type ApiAgent } from "../hooks/useAgents";
import Icon from "./Icon";
import Modal from "./Modal";
import RefreshButton from "./RefreshButton";
import AgentAvatar from "./AgentAvatar";
import SpeechSettings from "./SpeechSettings";

/** Selecting an action dismisses its menu; dialogs return to the visible trigger. */
function dismissActionMenu(button: HTMLButtonElement): HTMLElement {
  const menu = button.closest<HTMLDetailsElement>("details.agent-actions");
  if (!menu) return button;
  const actions = menu.querySelector<HTMLElement>(".agent-actions-list");
  if (actions) actions.inert = true;
  menu.open = false;
  return menu.querySelector<HTMLElement>("summary") || button;
}

/** Fixed viewport coordinates keep pointer hints near the cursor without clipping. */
function positionDeleteTooltip(trigger: HTMLElement, pointer?: {x: number; y: number}) {
  const tooltip = trigger.querySelector<HTMLElement>('[role="tooltip"]');
  if (!tooltip) return;
  const box = tooltip.getBoundingClientRect();
  const target = trigger.getBoundingClientRect();
  const margin = 8, offset = 12;
  let x = pointer ? pointer.x + offset : target.right - box.width;
  if (pointer && x + box.width > window.innerWidth - margin) x = pointer.x - box.width - offset;
  let y = pointer ? pointer.y - box.height / 2 : target.bottom + offset;
  if (!pointer && y + box.height > window.innerHeight - margin) y = target.top - box.height - offset;
  tooltip.style.setProperty('--tooltip-x', `${Math.max(margin, Math.min(x, window.innerWidth - box.width - margin))}px`);
  tooltip.style.setProperty('--tooltip-y', `${Math.max(margin, Math.min(y, window.innerHeight - box.height - margin))}px`);
}

export default function AgentsPanel({
  refreshVersion = 0,
  openSettingsForAgentId,
  onOpenedSettings,
  browserDeviceId, browserConnected = false, browserCredential, onTalk, talkBusy, onWakePhraseChange,
}: {
  refreshVersion?: number;
  openSettingsForAgentId?: string;
  onOpenedSettings?: () => void;
  onTalk?: (agent: ApiAgent) => void; talkBusy?: boolean; onWakePhraseChange?: (agentId: string) => void;
  browserDeviceId?: string; browserConnected?: boolean; browserCredential?: () => string | null;
}) {
  const api = useAgents();
  const runtimeTabsId = useId();
  const [runtimeTab, setRuntimeTab] = useState("configuration");
  const activationReturnFocus = useRef<HTMLElement | null>(null);
  const [activationId, setActivationId] = useState("");
  const [activationError, setActivationError] = useState("");
  const deleteReturnFocus = useRef<HTMLElement>(null);
  const [deleteId,setDeleteId]=useState("");
  const [deleteError,setDeleteError]=useState("");
  const [deleting,setDeleting]=useState(false);
  const voiceReturnFocus = useRef<HTMLElement>(null);
  const [voiceId, setVoiceId] = useState("");
  const [wakeId, setWakeId] = useState("");
  const wakeReturnFocus = useRef<HTMLElement | null>(null);
  const avatarReturnFocus = useRef<HTMLButtonElement>(null);
  const diagnosticsReturnFocus = useRef<HTMLElement>(null);
  const [avatarOpen, setAvatarOpen] = useState(false);
  const [diagnosticsId, setDiagnosticsId] = useState("");
  const [editingName, setEditingName] = useState(false);
  const [avatarError, setAvatarError] = useState("");
  const [avatarBusy, setAvatarBusy] = useState(false);
  const [agents, setAgents] = useState<ApiAgent[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [nameDraft, setNameDraft] = useState("");
  const [saved, setSaved] = useState("");
  const [identityBusy, setIdentityBusy] = useState(false);
  const [identityError, setIdentityError] = useState("");
  const [identitySaved, setIdentitySaved] = useState("");
  const wakeAgent = agents.find(agent => agent.id === wakeId);
  const voiceAgent = agents.find(agent => agent.id === voiceId);
  const diagnostics = agents.find(agent => agent.id === diagnosticsId);
  const deletingAgent = agents.find(agent=>agent.id === deleteId);
  const activatingAgent = agents.find(agent => agent.id === activationId);
  const selected = agents.find((agent) => agent.id === selectedId);
  const refresh = async () => {
    try {
      setAgents(await api.listAgents());
      setError("");
    } catch {
      setError("Unable to load routing agents. Try refreshing.");
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    void refresh();
    const update = () => {
      void refresh();
    };
    window.addEventListener("assistant-resource-changed", update);
    const policyUpdate = (event: Event) => {
      if ((event as CustomEvent).detail?.agentId) update();
    };
    window.addEventListener("speech-settings-changed", policyUpdate);
    return () => {
      window.removeEventListener("assistant-resource-changed", update);
      window.removeEventListener("speech-settings-changed", policyUpdate);
    };
  }, [refreshVersion]);

  useEffect(() => {
    if (!openSettingsForAgentId) return;
    const match = agents.find((agent) => agent.id === openSettingsForAgentId);
    if (!match) return;
    if (diagnosticsId !== match.id) {
      setError("");
      setIdentityError("");
      setIdentitySaved("");
      setRuntimeTab("configuration");
      setDiagnosticsId(match.id);
    }
    onOpenedSettings?.();
  }, [openSettingsForAgentId, agents, onOpenedSettings]);

  useEffect(() => {
    const closeMenus = (event: PointerEvent | KeyboardEvent) => {
      if (document.querySelector("dialog[open]")) return;
      const escape = event instanceof KeyboardEvent && event.key === "Escape";
      if (event instanceof KeyboardEvent && !escape) return;
      document.querySelectorAll<HTMLDetailsElement>(".agent-actions[open]").forEach(menu => {
        if (escape || !menu.contains(event.target as Node)) {
          // The close fade retains content briefly; remove its controls immediately.
          const actions = menu.querySelector<HTMLElement>(".agent-actions-list");
          if (actions) actions.inert = true;
          menu.open = false;
          if (escape) menu.querySelector<HTMLElement>("summary")?.focus();
        }
      });
    };
    document.addEventListener("pointerdown", closeMenus);
    document.addEventListener("keydown", closeMenus);
    return () => {document.removeEventListener("pointerdown", closeMenus); document.removeEventListener("keydown", closeMenus);};
  }, []);

  function requestActivation(agent: ApiAgent, trigger: HTMLButtonElement) {
    activationReturnFocus.current = trigger;
    setActivationError("");
    setActivationId(agent.id);
  }

  async function activate(agent: ApiAgent) {
    if (busy) return;
    setBusy(true);
    try {
      await api.activateAgent(agent.id);
      await refresh();
      setActivationId("");
      window.dispatchEvent(new Event("agent-route-changed"));
    } catch (error) {
      setActivationError(
        error instanceof Error
          ? error.message
          : "Unable to set the default agent. Refresh before retrying.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function uploadAvatar(file?: File) {
    if (!file || !selected || avatarBusy) return;
    if (!["image/png", "image/jpeg", "image/webp"].includes(file.type) || file.size > 1024 * 1024) {
      setAvatarError("Choose a PNG, JPEG or WebP image up to 1 MB."); return;
    }
    setAvatarBusy(true); setAvatarError("");
    try {
      const response = await ownerFetch(`/api/agents/${encodeURIComponent(selected.id)}/avatar`, {
        method: "POST", headers: {"Content-Type": file.type}, body: file,
      });
      if (!response.ok) throw new Error();
      const { avatar_url, avatar_revision }: Pick<ApiAgent, "avatar_url" | "avatar_revision"> = await response.json();
      setAgents(current => current.map(agent => agent.id === selected.id
        ? { ...agent, avatar_url, avatar_revision } : agent));
      setAvatarOpen(false); setSaved("Agent avatar saved.");
    } catch {setAvatarError("Avatar upload failed. Try another image or retry.");}
    finally {setAvatarBusy(false);}
  }


  return (
    <div className="space-y-5">
      <section className="card agent-inventory" aria-label="Agents available for use on voice devices">
        <div className="section-heading">
          <div>
            <h2>Agents available for use on voice devices</h2>
            <p>
              The default agent serves devices that have no explicit agent
              assignment.
            </p>
          </div>
          <RefreshButton label="Refresh agents" busy={loading || busy} onClick={refresh} />
        </div>
        {error && !diagnosticsId && !voiceId && (
          <p role="alert" className="p-5 text-red-300">
            {error}
          </p>
        )}
        {loading ? (
          <p role="status" className="p-5">
            Loading agents…
          </p>
        ) : agents.length === 0 ? (
          <div className="empty-state">
            <Icon name="agents" size={32} />
            <h3>No routing agents yet</h3>
            <p>
              Add a registered agent, or connect an external agent in Settings →
              Apps & Integrations.
            </p>
          </div>
        ) : (
          <ul className="agent-list">
            {agents.map((agent) => {
              const canDelete = agent.removable ?? !agent.builtin;
              const deleteBlocked = agent.active || !canDelete;
              return (
              <li key={agent.id} data-agent-id={agent.id}>
                <button className="agent-avatar-edit" aria-label={`Edit avatar for ${agent.name}`} title="Edit agent avatar" onClick={event => {
                  (avatarReturnFocus as {current:HTMLButtonElement|null}).current=event.currentTarget;
                  setSelectedId(agent.id); setAvatarError(""); setAvatarOpen(true);
                }}><AgentAvatar url={agent.avatar_url} revision={agent.avatar_revision}/><span className="avatar-edit-badge" aria-hidden="true">✎</span></button>
                <div className="agent-name">
                  <div className="agent-inline-title">
                    {editingName && selectedId === agent.id ? <form id="rename-agent" onSubmit={async event => {
            event.preventDefault(); if (!selected) return; setBusy(true); setError(""); setSaved("");
            try {const renamed = await api.renameAgent(selected.id, nameDraft.trim());
              setAgents(current => current.map(agent => agent.id === renamed.id ? {...agent, name:renamed.name} : agent));
              setNameDraft(renamed.name); setEditingName(false); setSaved("Agent name saved.");
              window.dispatchEvent(new Event("agent-route-changed"));
            } catch (failure) {setError(failure instanceof Error ? failure.message : "Unable to save the agent name.");}
            finally {setBusy(false);}
          }}><label className="sr-only" htmlFor="agent-name-edit">Agent name</label>
            <input id="agent-name-edit" value={nameDraft} maxLength={200} required disabled={busy} autoFocus
              onChange={event => setNameDraft(event.target.value)} onKeyDown={event => {if(event.key === "Escape" && !busy){setNameDraft(selected?.name || "");setEditingName(false);setError("");}}} />
            <div className="name-edit-actions"><button type="submit" aria-label="Save name" title="Save name" className="name-edit-save" disabled={busy || !nameDraft.trim()}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m5 12 4 4L19 6"/></svg></button>
            <button type="button" aria-label="Cancel name edit" title="Cancel name edit" className="name-edit-cancel" disabled={busy} onClick={() => {setNameDraft(selected?.name || ""); setEditingName(false); setError("");}}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg></button></div>
          </form> : <h3 aria-label={agent.name}>{agent.name}<button type="button" aria-label="Edit agent name" title="Edit agent name"
            onClick={() => {setSelectedId(agent.id); setNameDraft(agent.name); setEditingName(true); setSaved(""); setError("");}}><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><path d="m15 5 4 4M4 20l4-1L20 7a2.8 2.8 0 0 0-4-4L5 15Z" /></svg></button></h3>}
                  </div>
                  <p>
                    {agent.type_label || (agent.builtin ? "Built-in · agent plugin" : "Agent plugin")}
                  </p>
                </div>
                {agent.chat_only && <span className="pill">Chat-only · no voice</span>}
                {agent.active && <span className="pill">Default</span>}
                {!agent.active && <button
                  className="agent-route-action agent-default-action"
                  disabled={busy}
                  onClick={event => requestActivation(agent, event.currentTarget)}
                >
                  Set as default
                </button>}
                {onTalk && <button type="button" className="agent-talk focus-ring" aria-label={`Talk with ${agent.name}`}
                  title={`Talk with ${agent.name}`} disabled={talkBusy} onClick={() => onTalk(agent)}>
                  <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M8 4v16l13-8z" /></svg>
                </button>}
                <details className="agent-actions" onToggle={event => {
                  const actions = event.currentTarget.querySelector<HTMLElement>(".agent-actions-list");
                  if (actions) {
                    actions.inert = !event.currentTarget.open;
                    if (event.currentTarget.open) {
                      const trigger = event.currentTarget.querySelector("summary")!.getBoundingClientRect();
                      event.currentTarget.dataset.placement = trigger.bottom + 6 + actions.getBoundingClientRect().height > window.innerHeight - 16 ? "above" : "below";
                    }
                  }
                }}><summary aria-label={`Actions for ${agent.name}`} onClick={event => {
                  const menu = event.currentTarget.parentElement as HTMLDetailsElement;
                  const actions = menu.querySelector<HTMLElement>(".agent-actions-list");
                  if (actions) actions.inert = menu.open;
                }}>⋯</summary><div className="agent-actions-list">
                <button className="agent-route-action" aria-label={`Voice pipeline for ${agent.name}`}
                  onClick={event => {(voiceReturnFocus as {current: HTMLElement | null}).current = dismissActionMenu(event.currentTarget); setVoiceId(agent.id);}}><Icon name="voice-pipeline" size={20}/>Voice pipeline</button>
                <button type="button" className="agent-route-action" aria-label={`Wake word for ${agent.name}`}
                  onClick={event => { wakeReturnFocus.current = dismissActionMenu(event.currentTarget); setWakeId(agent.id); }}><Icon name="mic" size={20}/>Wake word</button>
                <button className="agent-route-action" aria-label={`Agent settings for ${agent.name}`} title="Agent settings"
                  onClick={event => { (diagnosticsReturnFocus as {current: HTMLElement | null}).current = dismissActionMenu(event.currentTarget); setError(""); setIdentityError(""); setIdentitySaved(""); setRuntimeTab("configuration"); setDiagnosticsId(agent.id); }}><Icon name="agent-runtime" size={20}/>Agent settings</button>
                <span className="agent-action-tooltip-trigger"
                  tabIndex={deleteBlocked ? 0 : undefined}
                  aria-label={deleteBlocked ? `Delete ${agent.name} unavailable` : undefined}
                  aria-describedby={deleteBlocked ? `delete-reason-${agent.id}` : undefined}
                  onPointerEnter={event => { if (event.pointerType !== "touch") positionDeleteTooltip(event.currentTarget, {x:event.clientX,y:event.clientY}); }}
                  onPointerMove={event => { if (event.pointerType !== "touch") positionDeleteTooltip(event.currentTarget, {x:event.clientX,y:event.clientY}); }}
                  onFocus={event => { if (event.currentTarget.matches(":focus-visible")) positionDeleteTooltip(event.currentTarget); }}
                  onPointerDown={event => { if (deleteBlocked) {
                    event.currentTarget.focus();
                    positionDeleteTooltip(event.currentTarget, event.pointerType === "touch" ? undefined : {x:event.clientX,y:event.clientY});
                  } }}>
                  <button type="button" className="agent-delete-action" disabled={deleteBlocked || busy} onClick={event => {
                    (deleteReturnFocus as {current:HTMLElement|null}).current=dismissActionMenu(event.currentTarget); setDeleteId(agent.id); setDeleteError("");
                  }}><Icon name="trash" size={20}/>Delete agent</button>
                  {deleteBlocked && <span role="tooltip" className="agent-action-tooltip" id={`delete-reason-${agent.id}`}>
                    {agent.active ? "Set another agent as default first" : "Bundled agent cannot be deleted"}
                  </span>}
                </span>
                </div></details>
              </li>
              );
            })}
          </ul>
        )}
      </section>
      {saved && <p role="status">{saved}</p>}
      {activatingAgent && <Modal title="Set default agent" returnFocus={activationReturnFocus} onClose={() => { if (!busy) setActivationId(""); }}>
        <p>Make <strong>{activatingAgent.name}</strong> the default fallback route for unassigned devices?</p>
        <p>This changes server routing, not just your Voice Assistant. Devices with an explicit agent assignment keep their assigned route.</p>
        {activationError && <p role="alert">{activationError}</p>}
        <div className="modal-actions">
          <button type="button" disabled={busy} onClick={() => setActivationId("")}>Cancel</button>
          <button type="button" className="button-primary" disabled={busy} onClick={() => void activate(activatingAgent)}>{busy ? "Setting default…" : "Set as default"}</button>
        </div>
      </Modal>}
      {deletingAgent && <Modal title="Delete agent" returnFocus={deleteReturnFocus} onClose={()=>{if(!deleting)setDeleteId("");}}>
        <p>Delete <strong>{deletingAgent.name}</strong>? Assigned devices will use their next available agent or the server default.</p>
        {deleteError && <p role="alert">{deleteError}</p>}
        {deleting && <p role="status">Deleting agent…</p>}
        <div className="modal-actions"><button type="button" disabled={deleting} onClick={()=>setDeleteId("")}>Cancel</button>
        <button type="button" className="button-primary" disabled={deleting} onClick={async()=>{
          setDeleting(true);setDeleteError("");
          try { await api.deleteAgent(deletingAgent.id); await refresh(); setDeleteId("");setSelectedId("");setDiagnosticsId(""); window.dispatchEvent(new Event("agent-route-changed")); document.querySelector<HTMLButtonElement>('.agent-create-action > button')?.focus(); }
          catch(err){setDeleteError(err instanceof Error?err.message:"Unable to delete agent. Refresh and retry.");}
          finally {setDeleting(false);}
        }}>{deleting?"Deleting…":"Delete agent"}</button></div>
      </Modal>}
      {wakeAgent && <Modal title="Wake word" returnFocus={wakeReturnFocus} onClose={() => setWakeId("")}>
        <p>Set the phrase this browser uses when talking with <strong>{wakeAgent.name}</strong>. Wake detection requires Chrome’s on-device English speech pack; the Action button still works without it.</p>
        <WakePhrase key={wakeAgent.id} phrase={loadWakePhrase(wakeAgent.id)} save={phrase => {
          saveWakePhrase(phrase, wakeAgent.id);
          onWakePhraseChange?.(wakeAgent.id);
          setWakeId("");
        }} />
      </Modal>}
      {voiceAgent && <Modal title="Voice pipeline" className="agent-detail-modal agent-detail agent-voice-modal"
        returnFocus={voiceReturnFocus} onClose={() => setVoiceId("")}>
        <h3 title={voiceAgent.name}>{voiceAgent.name}</h3>
        <SpeechSettings onSaved={() => setVoiceId("")} key={`voice-${voiceAgent.id}`} agentId={voiceAgent.id} agentName={voiceAgent.name} agentType={voiceAgent.type}
          pluginId={voiceAgent.plugin_id} instanceSettingsSchema={voiceAgent.instance_settings_schema}
          browserDeviceId={browserDeviceId} browserConnected={browserConnected} browserCredential={browserCredential} />
      </Modal>}
      {avatarOpen && selected && <Modal title="Edit agent avatar" className="avatar-editor-modal" returnFocus={avatarReturnFocus}
        onClose={() => {if (!avatarBusy) setAvatarOpen(false);}}>
        <p>Choose a PNG, JPEG or WebP image up to 1 MB.</p>
        <label className="avatar-dropzone" onDragOver={event => event.preventDefault()} onDrop={event => {
          event.preventDefault(); if (!avatarBusy) void uploadAvatar(event.dataTransfer.files[0]);
        }}>
          <AgentAvatar url={selected.avatar_url} revision={selected.avatar_revision} />
          <strong>{avatarBusy ? "Uploading…" : "Drop an image here or choose a file"}</strong>
          <input type="file" aria-label="Choose agent avatar" accept="image/png,image/jpeg,image/webp" disabled={avatarBusy}
            onChange={event => {const file = event.target.files?.[0]; event.target.value = ""; if (file) void uploadAvatar(file);}} />
        </label>
        {avatarError && <p role="alert">{avatarError}</p>}
        <div className="modal-actions"><button disabled={avatarBusy} onClick={() => setAvatarOpen(false)}>Cancel</button></div>
      </Modal>}
      {diagnostics && <Modal title="Agent settings" className="agent-detail-modal agent-detail agent-diagnostics-modal"
        returnFocus={diagnosticsReturnFocus} onClose={() => setDiagnosticsId("")}>
        <div className="agent-runtime-identity">
          <h3>{diagnostics.name}</h3>
          {diagnostics.active && <span className="pill">Default</span>}
          {!diagnostics.active && <button className="agent-route-action agent-default-action" disabled={busy} onClick={event => requestActivation(diagnostics, event.currentTarget)}>
            Set as default
          </button>}
        </div>
        {error && <p role="alert">{error}</p>}
        <div className="runtime-tabs" role="tablist" aria-label="Agent settings sections">
          {["configuration", "diagnostics"].map((tab,index) => <button type="button" role="tab" key={tab}
            id={`${runtimeTabsId}-${tab}`} aria-controls={`${runtimeTabsId}-${tab}-panel`} aria-selected={runtimeTab === tab} tabIndex={runtimeTab === tab ? 0 : -1}
            onClick={() => setRuntimeTab(tab)} onKeyDown={event => {
              if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
              event.preventDefault(); const next = event.key === "Home" ? "configuration" : event.key === "End" ? "diagnostics" : index ? "configuration" : "diagnostics";
              setRuntimeTab(next); document.getElementById(`${runtimeTabsId}-${next}`)?.focus();
            }}>{tab === "configuration" ? "Configuration" : "Diagnostics"}</button>)}
        </div>
        <section className="runtime-panel" role="tabpanel" id={`${runtimeTabsId}-configuration-panel`} aria-labelledby={`${runtimeTabsId}-configuration`} hidden={runtimeTab !== "configuration"}>
          {diagnostics.instance_settings_schema?.length ? (
            <AgentInstanceSettings
              key={`${diagnostics.plugin_id || diagnostics.type}:${diagnostics.id}`}
              pluginId={diagnostics.plugin_id || diagnostics.type}
              agentId={diagnostics.id}
              fallbackFields={diagnostics.instance_settings_schema}
            />
          ) : !["openclaw", "openclaw-direct"].includes(diagnostics.type) ? (
            <SupportSettings agentId={diagnostics.id} />
          ) : (
            <p>Runtime configuration is managed by this agent’s integration. See Diagnostics for its configuration source and connection guidance.</p>
          )}
          <div className="agent-toggle-row">
            <button
              type="button"
              role="switch"
              className="agent-toggle-switch focus-ring"
              aria-label="Share speaker identity with Live S2S"
              aria-checked={diagnostics.share_human_identity_with_live ?? true}
              aria-describedby={`${runtimeTabsId}-share-speaker-help`}
              disabled={identityBusy}
              onClick={async () => {
                const next = !(diagnostics.share_human_identity_with_live ?? true);
                setIdentityBusy(true);
                setIdentityError("");
                setIdentitySaved("");
                try {
                  const updated = await api.updateAgentSettings(diagnostics.id, {
                    share_human_identity_with_live: next,
                  });
                  setAgents((current) =>
                    current.map((item) =>
                      item.id === updated.id
                        ? { ...item, share_human_identity_with_live: updated.share_human_identity_with_live }
                        : item,
                    ),
                  );
                  setIdentitySaved("Live speaker identity setting saved.");
                } catch (err) {
                  setIdentityError(
                    err instanceof Error
                      ? err.message
                      : "Unable to save agent settings. Refresh before retrying.",
                  );
                } finally {
                  setIdentityBusy(false);
                }
              }}
            >
              <span className="segmented-control segmented-control--compact" aria-hidden="true">
                <span
                  className="segmented-option agent-toggle-slot"
                  data-selected={!(diagnostics.share_human_identity_with_live ?? true)}
                />
                <span
                  className="segmented-option agent-toggle-slot"
                  data-selected={diagnostics.share_human_identity_with_live ?? true}
                />
              </span>
              <span>Share speaker identity with Live S2S</span>
            </button>
            <p id={`${runtimeTabsId}-share-speaker-help`} className="agent-toggle-help">
              Send voice-identified speaker names to the Live S2S backend. Local speaker display stays active when off.
            </p>
            {identityError && <p role="alert">{identityError}</p>}
            {identitySaved && <p role="status">{identitySaved}</p>}
          </div>
        </section>
        <section className="runtime-panel" role="tabpanel" id={`${runtimeTabsId}-diagnostics-panel`} aria-labelledby={`${runtimeTabsId}-diagnostics`} hidden={runtimeTab !== "diagnostics"}>
        <p>Provider changes apply to new turns. Reconnect WebRTC after changing providers. Readiness checks availability, not model inference; unavailable providers do not fall back automatically.</p>
        <p>
          {diagnostics.type_label || (diagnostics.builtin ? "Built-in · agent plugin" : "Agent plugin")}
        </p>
        <p>
          This route is shared by devices. Changing its display name does
          not change routing or access.
        </p>
        <p>
          Agent ID: <code>{diagnostics.id}</code>
        </p>
        <p>
          {diagnostics.active
            ? "Fallback for unassigned devices only. Explicit device assignments and your independent Voice Assistant selection are unchanged."
            : "Not the shared default. Explicit device assignments remain separate."}{" "}
          Setting the default does not prove the integration is online or
          ready; check the agent’s voice pipeline and device diagnostics.
        </p>
        <IntegrationMetadata metadata={diagnostics.integration_metadata} />
        </section>
      </Modal>}
      <p className="text-sm text-zinc-400">
        Connect external agents in Settings → Apps &amp; Integrations.
      </p>
    </div>
  );
}
