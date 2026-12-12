import { useEffect, useState } from "react";
import { ownerFetch } from "../auth/api";
import Icon from "./Icon";

export default function HumanAvatar({
  url: avatarUrl,
  revision,
  size = 24,
  className = "",
}: {
  url?: string;
  revision?: string;
  size?: number;
  className?: string;
}) {
  const [image, setImage] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let url = "";
    setImage("");
    if (!avatarUrl) return;
    ownerFetch(avatarUrl, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) return;
        const blob = await response.blob();
        if (!controller.signal.aborted) {
          url = URL.createObjectURL(blob);
          setImage(url);
        }
      })
      .catch(() => {});
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [avatarUrl, revision]);

  return (
    <span className={`resource-icon agent-avatar ${className}`.trim()}>
      {avatarUrl && image ? (
        <img src={image} alt="" />
      ) : (
        <Icon name="users" size={size} />
      )}
    </span>
  );
}
