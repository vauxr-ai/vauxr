import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ownerFetch, jsonResponse, randomId } from "../auth/api";
import Icon from "./Icon";
import { useAgents, type ApiAgent } from "../hooks/useAgents";

export type ChatLine = { id: string; text: string; label?: string };

interface Props {
  browserId: string;
  credential: () => string;
  epoch: number;
  connected: boolean;
  transcript?: ChatLine[];
  onTextTurn?: (role: "user" | "assistant", text: string, typed: boolean) => void;
  onSwitch: () => void;
}

export default function CompanionControls({ browserId, credential, epoch, connected, transcript = [], onTextTurn, onSwitch }: Props) {
  const { listAgents } = useAgents();
  const [agents, setAgents] = useState<ApiAgent[]>([]);
  const [agentId, setAgentId] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [chatBusy, setChatBusy] = useState(false);
  const [text, setText] = useState("");
  const [sentText, setSentText] = useState("");
  const [reply, setReply] = useState("");
  const [chatError, setChatError] = useState("");
  // A reply from the previous device session or agent route must not enter this Chat.
  const chatGeneration = useRef(0);
  const composing = useRef(false);
  const chatList = useRef<HTMLUListElement>(null);
  const followChat = useRef(true);
  const [chatOpen, setChatOpen] = useState(false);
  useLayoutEffect(() => {
    const list = chatList.current;
    // Read follow intent from the last scroll, before new content changed the height.
    if (list && chatOpen && followChat.current) list.scrollTop = list.scrollHeight;
  }, [chatOpen, transcript, sentText, reply]);
  const canSend = connected && !!browserId && !!text.trim() && !busy && !chatBusy;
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

  const showAgentHint = !agents.some(agent => agent.id === agentId);

  return <div className="companion-controls auth-panel space-y-3">
    <label>Conversation agent
      <select aria-describedby={showAgentHint ? "companion-agent-hint" : undefined} aria-label="Conversation agent" value={agentId} disabled={!browserId || busy || chatBusy}
        onChange={async event => {
          const value = event.target.value;
          chatGeneration.current++;
          setBusy(true); setError("");
          setSentText(""); setReply(""); setChatError("");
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
    {showAgentHint && <p id="companion-agent-hint" className="text-xs">Select a conversation agent for this browser.</p>}
    <details className="chat-card" onToggle={event => {
      if (event.currentTarget.open) followChat.current = true;
      setChatOpen(event.currentTarget.open);
    }}>
      <summary className="focus-ring"><Icon name="chevron-right" size={14} />Chat</summary>
      <ul ref={chatList} aria-label="Conversation transcript" aria-live="polite" onScroll={event => {
        const list = event.currentTarget;
        if (chatOpen) followChat.current = list.scrollHeight - list.clientHeight - list.scrollTop <= 24;
      }}>
        {transcript.map(line => <li key={line.id} aria-label={line.label}>{line.text}</li>)}
        {!onTextTurn && sentText && <li>You: {sentText}</li>}
        {!onTextTurn && reply && <li aria-label="Agent text response">Agent: {reply}</li>}
        {!transcript.length && (onTextTurn || (!sentText && !reply)) && <li>Your transcript will appear here.</li>}
      </ul>
      <form className="companion-text" onSubmit={event => {
      event.preventDefault();
      if (!canSend || composing.current) return;
      const message = text.trim();
      const attempt = chatGeneration.current;
      setChatBusy(true); setChatError("");
      if (onTextTurn) onTextTurn("user", message, true);
      else { setSentText(message); setReply(""); }
      void request("chat", { request_id: randomId(), text: message }).then(result => {
        if (attempt !== chatGeneration.current) return;
        if (typeof result.text === "string") {
          if (onTextTurn) onTextTurn("assistant", result.text, true);
          else setReply(result.text);
        }
        setText("");
        setRefresh(n => n + 1);
        window.dispatchEvent(new Event("companion-resource-changed"));
        window.dispatchEvent(new Event("agent-route-changed"));
      }).catch(() => setChatError("Text request failed or its outcome is uncertain. Check action status before sending again."))
        .finally(() => setChatBusy(false));
    }}>
        <div className="companion-text-field">
          <input aria-label="Message" placeholder="Message…" type="text" maxLength={2000} className="focus-ring"
            value={text} disabled={!connected || !browserId || chatBusy}
            onChange={event => setText(event.target.value)}
            onCompositionStart={() => { composing.current = true; }}
            onCompositionEnd={() => { composing.current = false; }}
            onKeyDown={event => {
              // An IME confirmation Enter must not implicitly submit this form.
              if (event.key === "Enter" && (composing.current || event.nativeEvent.isComposing || event.keyCode === 229))
                event.preventDefault();
            }} />
          <button type="submit" className="send-text focus-ring" aria-label="Send text" disabled={!canSend}>
            <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor"
              strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
              <path d="m22 2-7 20-4-9-9-4 20-7ZM22 2 11 13" />
            </svg>
          </button>
        </div>
        {chatBusy && <p role="status">Waiting for agent…</p>}
        {chatError && <p role="alert">{chatError}</p>}
      </form>
    </details>
    {error && <p role="alert">{error}</p>}
  </div>;
}
