import { useCallback, useMemo } from "react";
import { jsonResponse, ownerFetch } from "../auth/api";

export interface ApiUser {
  id: string;
  name: string;
  created_at: string;
  has_voiceprint: boolean;
  sample_count: number;
  avatar_url?: string;
  avatar_revision?: string;
}

export interface IdentifiedSpeaker {
  id: string;
  name: string;
  confidence: number;
  sticky: boolean;
  avatar_url?: string;
  avatar_revision?: string;
}

export function useUsers() {
  const listUsers = useCallback(async (): Promise<ApiUser[]> => {
    const res = await ownerFetch("/api/users");
    return jsonResponse(res);
  }, []);

  const createUser = useCallback(async (name: string): Promise<ApiUser> => {
    const res = await ownerFetch("/api/users", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    return jsonResponse(res);
  }, []);

  const renameUser = useCallback(async (id: string, name: string): Promise<ApiUser> => {
    const res = await ownerFetch(`/api/users/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    return jsonResponse(res);
  }, []);

  const deleteUser = useCallback(async (id: string): Promise<void> => {
    const res = await ownerFetch(`/api/users/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    await jsonResponse(res);
  }, []);

  const uploadUserAvatar = useCallback(
    async (id: string, file: File): Promise<Pick<ApiUser, "avatar_url" | "avatar_revision">> => {
      const res = await ownerFetch(`/api/users/${encodeURIComponent(id)}/avatar`, {
        method: "POST",
        headers: { "Content-Type": file.type },
        body: file,
      });
      return jsonResponse(res);
    },
    [],
  );

  const deleteUserAvatar = useCallback(async (id: string): Promise<void> => {
    const res = await ownerFetch(`/api/users/${encodeURIComponent(id)}/avatar`, {
      method: "DELETE",
    });
    await jsonResponse(res);
  }, []);

  const enrollVoiceprint = useCallback(
    async (id: string, samplesBase64: string[], replace = true): Promise<ApiUser> => {
      const res = await ownerFetch(`/api/users/${encodeURIComponent(id)}/voiceprint`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ samples: samplesBase64, replace }),
      });
      return jsonResponse(res);
    },
    [],
  );

  const clearVoiceprint = useCallback(async (id: string): Promise<ApiUser> => {
    const res = await ownerFetch(`/api/users/${encodeURIComponent(id)}/voiceprint`, {
      method: "DELETE",
    });
    return jsonResponse(res);
  }, []);

  return useMemo(
    () => ({
      listUsers,
      createUser,
      renameUser,
      deleteUser,
      uploadUserAvatar,
      deleteUserAvatar,
      enrollVoiceprint,
      clearVoiceprint,
    }),
    [
      listUsers,
      createUser,
      renameUser,
      deleteUser,
      uploadUserAvatar,
      deleteUserAvatar,
      enrollVoiceprint,
      clearVoiceprint,
    ],
  );
}
