import { useCallback, useMemo } from "react";
import { jsonResponse, ownerFetch } from "../auth/api";

export interface ApiHuman {
  id: string;
  name: string;
  created_at: string;
  has_voiceprint: boolean;
  sample_count: number;
  avatar_url?: string;
  avatar_revision?: string;
}

export interface IdentifiedHuman {
  id: string;
  name: string;
  confidence: number;
  sticky: boolean;
  avatar_url?: string;
  avatar_revision?: string;
}

export function useHumans() {
  const listHumans = useCallback(async (): Promise<ApiHuman[]> => {
    const res = await ownerFetch("/api/humans");
    return jsonResponse(res);
  }, []);

  const createHuman = useCallback(async (name: string): Promise<ApiHuman> => {
    const res = await ownerFetch("/api/humans", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    return jsonResponse(res);
  }, []);

  const renameHuman = useCallback(async (id: string, name: string): Promise<ApiHuman> => {
    const res = await ownerFetch(`/api/humans/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    return jsonResponse(res);
  }, []);

  const deleteHuman = useCallback(async (id: string): Promise<void> => {
    const res = await ownerFetch(`/api/humans/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    await jsonResponse(res);
  }, []);

  const uploadHumanAvatar = useCallback(
    async (id: string, file: File): Promise<Pick<ApiHuman, "avatar_url" | "avatar_revision">> => {
      const res = await ownerFetch(`/api/humans/${encodeURIComponent(id)}/avatar`, {
        method: "POST",
        headers: { "Content-Type": file.type },
        body: file,
      });
      return jsonResponse(res);
    },
    [],
  );

  const deleteHumanAvatar = useCallback(async (id: string): Promise<void> => {
    const res = await ownerFetch(`/api/humans/${encodeURIComponent(id)}/avatar`, {
      method: "DELETE",
    });
    await jsonResponse(res);
  }, []);

  const enrollVoiceprint = useCallback(
    async (id: string, samplesBase64: string[], replace = true): Promise<ApiHuman> => {
      const res = await ownerFetch(`/api/humans/${encodeURIComponent(id)}/voiceprint`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ samples: samplesBase64, replace }),
      });
      return jsonResponse(res);
    },
    [],
  );

  const clearVoiceprint = useCallback(async (id: string): Promise<ApiHuman> => {
    const res = await ownerFetch(`/api/humans/${encodeURIComponent(id)}/voiceprint`, {
      method: "DELETE",
    });
    return jsonResponse(res);
  }, []);

  return useMemo(
    () => ({
      listHumans,
      createHuman,
      renameHuman,
      deleteHuman,
      uploadHumanAvatar,
      deleteHumanAvatar,
      enrollVoiceprint,
      clearVoiceprint,
    }),
    [
      listHumans,
      createHuman,
      renameHuman,
      deleteHuman,
      uploadHumanAvatar,
      deleteHumanAvatar,
      enrollVoiceprint,
      clearVoiceprint,
    ],
  );
}
