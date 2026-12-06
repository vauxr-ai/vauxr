import { useEffect, useRef, useState } from "react";
import { ownerFetch, jsonResponse, randomId } from "../auth/api";
import { useAgents, type ApiAgent } from "../hooks/useAgents";

interface Props {
  browserId: string;
  credential: () => string;
  epoch: number;
  onSwitch: () => void;
}

export default function CompanionControls({ browserId, credential, epoch, onSwitch }: Props) {
  const { listAgents } = useAgents();
  const [agents, setAgents] = useState<ApiAgent[]>([]);
  const [agentId, setAgentId] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [chatBusy, setChatBusy] = useState(false);
  const [text, setText] = useState("");
  const [reply, setReply] = useState("");
  const [chatError, setChatError] = useState("");
  const chatGeneration = useRef(0);
  useEffect(() => { chatGeneration.current++; return () => {chatGeneration.current++;}; }, [browserId, epoch]);
  const [refresh, setRefresh] = useState(0);
  const request = async (action: string, body: object) => jsonResponse(await ownerFetch(`/api/companion/${action}`, {
    method: "POST", headers: { "X-Vauxr-Browser": credential() },
    body: JSON.stringify({ browser_id: browserId, ...body }),
  }));

  useEffect(() => {
    let alive = true;
    void listAgents().then(rows => { if (alive) setAgents(rows); }).catch(() => {});
    if (browserId) void ownerFetch(`/api/devices/${encodeURIComponent(browserId)}/speech`)
      .then(jsonResponse).then(data => { if (alive) setAgentId(data.policy?.agent_id || ""); }).catch(() => {});
    return () => { alive = false; };
  }, [browserId, epoch, listAgents, refresh]);

  return <div className="companion-controls auth-panel space-y-3">
    <label>Conversation agent
      <select aria-describedby="companion-selected-agent" aria-label="Conversation agent" value={agentId} disabled={!browserId || busy || chatBusy}
        onChange={async event => {
          const value = event.target.value;
          chatGeneration.current++;
          setBusy(true); setError("");
          setReply(""); setChatError("");
          onSwitch();
          try {
            await request("select", { agent_id: value });
            setAgentId(value); setRefresh(n => n + 1);
            window.dispatchEvent(new Event("agent-route-changed"));
          } catch {
            setError("Unable to switch. Resolve browser voice override conflicts in Devices, then retry.");
          } finally {
            setBusy(false);
          }
        }}>
        <option value="" disabled>{browserId ? "Choose agent" : "Connect this browser first"}</option>
        {agents.map(agent => <option key={agent.id} value={agent.id}>{agent.name}{agent.chat_only ? " · Chat-only" : ""}</option>)}
      </select>
    </label>
    <p id="companion-selected-agent" className="text-xs">{agents.find(agent => agent.id === agentId)?.name || "Select a conversation agent for this browser."}</p>
    <form className="companion-text" onSubmit={event => {
      event.preventDefault();
      if (!browserId || !text.trim() || busy || chatBusy) return;
      const message = text.trim();
      const attempt = chatGeneration.current;
      setChatBusy(true); setChatError(""); setReply("");
      void request("chat", { request_id: randomId(), text: message }).then(result => {
        if (attempt !== chatGeneration.current) return;
        setReply(result.text); setText("");
        setRefresh(n => n + 1);
        window.dispatchEvent(new Event("companion-resource-changed"));
        window.dispatchEvent(new Event("agent-route-changed"));
      }).catch(() => setChatError("Text request failed or its outcome is uncertain. Check action status before sending again."))
        .finally(() => setChatBusy(false));
    }}>
      <label>Text message
        <textarea aria-label="Text message" maxLength={2000} rows={2}
          value={text} disabled={!browserId || chatBusy} onChange={event => setText(event.target.value)} />
      </label>
      <button disabled={!browserId || !text.trim() || busy || chatBusy}>{chatBusy ? "Waiting for agent…" : "Send text"}</button>
      {chatError && <p role="alert">{chatError}</p>}
      {reply && <p className="companion-reply" role="status" aria-label="Agent text response">{reply}</p>}
    </form>
    {error && <p role="alert">{error}</p>}
  </div>;
}
