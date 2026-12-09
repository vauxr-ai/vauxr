import { useEffect, useState } from "react";
import { ownerFetch } from "../auth/api";
import Icon from "./Icon";

export default function AgentAvatar({ url: avatarUrl, revision }: {url?: string; revision?: string}) {
  const [image, setImage] = useState("");
  useEffect(() => {
    const controller = new AbortController(); let url = "";
    setImage("");
    // Callers supply a URL only when metadata confirms the avatar exists.
    if (!avatarUrl) return;
    ownerFetch(avatarUrl, {signal: controller.signal})
      .then(async response => {
        if (!response.ok) return;
        const blob = await response.blob();
        if (!controller.signal.aborted) { url = URL.createObjectURL(blob); setImage(url); }
      }).catch(() => {});
    return () => { controller.abort(); if (url) URL.revokeObjectURL(url); };
  }, [avatarUrl, revision]);
  return <span className="resource-icon agent-avatar">{avatarUrl && image ? <img src={image} alt="" /> : <Icon name="agents" size={24} />}</span>;
}
