import { apiGet, apiPost } from "@/utils/request";
import type { KbJobItem } from "@/types/api";

const jobsBase = (kbId: string) => `/knowledge-bases/${encodeURIComponent(kbId)}/jobs`;

export const listKbJobs = (
  kbId: string,
  params?: { activeOnly?: boolean; jobType?: string; limit?: number },
) => {
  const qs = new URLSearchParams();
  if (params?.activeOnly) qs.set("active_only", "true");
  if (params?.jobType) qs.set("job_type", params.jobType);
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiGet<{ items: KbJobItem[] }>(`${jobsBase(kbId)}${suffix}`);
};

export const getKbJob = (kbId: string, jobId: string) =>
  apiGet<KbJobItem>(`${jobsBase(kbId)}/${encodeURIComponent(jobId)}`);

export const cancelKbJob = (kbId: string, jobId: string) =>
  apiPost<KbJobItem>(`${jobsBase(kbId)}/${encodeURIComponent(jobId)}/cancel`);
