import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ownerFetch, jsonResponse, randomId } from "../auth/api";
import Icon from "./Icon";

export type ChatLine = { id: string; text: string; label?: string };

interface Props {
  browserId: string;
  credential: () => string;
  connected: boolean;
  transcript?: ChatLine[];
  onTextTurn?: (role: "user" | "assistant", text: string, typed: boolean) => void;
}

export default function CompanionControls({ browserId, credential, connected, transcript = [], onTextTurn }: Props) {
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
  const canSend = connected && !!browserId && !!text.trim() && !chatBusy;
  useEffect(() => () => { chatGeneration.current++; }, [browserId]);
  const request = async (action: string, body: object) => jsonResponse(await ownerFetch(`/api/companion/${action}`, {
    method: "POST", headers: { "X-Vauxr-Browser": credential() },
    body: JSON.stringify({ browser_id: browserId, ...body }),
  }));

  return <div className="companion-controls auth-panel space-y-3">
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
  </div>;
}
