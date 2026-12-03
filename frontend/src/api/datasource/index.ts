import { apiDelete, apiGet, apiPost } from "@/utils/request";
import type { ConnectorItem, SyncJobItem, SyncTriggerResult } from "@/types/api";

const connBase = (kbId: string) => `/knowledge-bases/${encodeURIComponent(kbId)}/connectors`;

export const listConnectors = (kbId: string) => apiGet<ConnectorItem[]>(connBase(kbId));

export const createConnector = (
  kbId: string,
  payload: {
    connector_type: "local_dir" | "github" | "rss" | "feishu" | "notion";
    name: string;
    config: Record<string, unknown>;
    cron_expr?: string | null;
    enabled?: boolean;
  },
) => apiPost<ConnectorItem>(connBase(kbId), payload);

export const triggerConnectorSync = (kbId: string, connectorId: string) =>
  apiPost<SyncTriggerResult>(`${connBase(kbId)}/${encodeURIComponent(connectorId)}/sync`);

export const listConnectorJobs = (kbId: string, connectorId: string) =>
  apiGet<SyncJobItem[]>(`${connBase(kbId)}/${encodeURIComponent(connectorId)}/jobs`);

export const deleteConnector = (kbId: string, connectorId: string) =>
  apiDelete(`${connBase(kbId)}/${encodeURIComponent(connectorId)}`);
