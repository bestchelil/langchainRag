import type { ImChannelCreatePayload, ImChannelItem } from "@/types/api";
import { apiDelete, apiGet, apiPost } from "@/utils/request";

const chBase = (kbId: string) => `/knowledge-bases/${encodeURIComponent(kbId)}/channels`;

export const listChannels = (kbId: string) => apiGet<ImChannelItem[]>(chBase(kbId));

export const createChannel = (kbId: string, payload: ImChannelCreatePayload) =>
  apiPost<ImChannelItem>(chBase(kbId), payload);

export const deleteChannel = (kbId: string, channelId: string) =>
  apiDelete<void>(`${chBase(kbId)}/${encodeURIComponent(channelId)}`);
