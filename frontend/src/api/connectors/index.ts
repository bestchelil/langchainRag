import type {
  ConnectorCreatePayload,
  ConnectorItem,
  ConnectorUpdatePayload,
  SyncJobItem,
} from "@/types/api";
import { apiDelete, apiGet, apiPatch, apiPost } from "@/utils/request";

const connBase = (kbId: string) => `/knowledge-bases/${encodeURIComponent(kbId)}/connectors`;

export const listConnectors = (kbId: string) => apiGet<ConnectorItem[]>(connBase(kbId));

export const getConnector = (kbId: string, connectorId: string) =>
  apiGet<ConnectorItem>(`${connBase(kbId)}/${encodeURIComponent(connectorId)}`);

export const createConnector = (kbId: string, payload: ConnectorCreatePayload) =>
  apiPost<ConnectorItem>(connBase(kbId), payload);

export const updateConnector = (
  kbId: string,
  connectorId: string,
  payload: ConnectorUpdatePayload,
) => apiPatch<ConnectorItem>(`${connBase(kbId)}/${encodeURIComponent(connectorId)}`, payload);

export const deleteConnector = (kbId: string, connectorId: string, deleteSources = false) =>
  apiDelete<void>(
    `${connBase(kbId)}/${encodeURIComponent(connectorId)}?delete_sources=${deleteSources ? "true" : "false"}`,
  );

export const triggerConnectorSync = (kbId: string, connectorId: string, asyncProcess = false) =>
  apiPost<SyncJobItem>(
    `${connBase(kbId)}/${encodeURIComponent(connectorId)}/sync?async_process=${asyncProcess ? "true" : "false"}`,
  );

export const listConnectorJobs = (kbId: string, connectorId: string, limit = 20) =>
  apiGet<SyncJobItem[]>(
    `${connBase(kbId)}/${encodeURIComponent(connectorId)}/jobs?limit=${limit}`,
  );

export const getConnectorJob = (kbId: string, connectorId: string, jobId: string) =>
  apiGet<SyncJobItem>(
    `${connBase(kbId)}/${encodeURIComponent(connectorId)}/jobs/${encodeURIComponent(jobId)}`,
  );
