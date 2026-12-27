import { computed, ref } from "vue";
import { defineStore } from "pinia";

import { cancelKbJob, listKbJobs } from "@/api/jobs";
import type { KbJobItem } from "@/types/api";

const ACTIVE_STATUSES = new Set(["queued", "running"]);
const RECENT_FINISH_WINDOW_MS = 10 * 60 * 1000;
const POLL_INTERVAL_MS = 2000;

export function formatDurationSec(sec?: number | null): string {
  if (sec == null || !Number.isFinite(sec) || sec <= 0) return "";
  const s = Math.max(1, Math.round(sec));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  if (m < 60) return rem ? `${m}m${rem}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return remM ? `${h}h${remM}m` : `${h}h`;
}

export const JOB_TYPE_LABEL: Record<string, string> = {
  ingest: "文档入库",
  vector_reindex: "向量重建",
  graph_source: "文档图谱",
  graph_rebuild: "全库图谱",
  wiki_ingest: "Auto-Wiki",
};

export const JOB_STAGE_LABEL: Record<string, string> = {
  queued: "排队中",
  parsing: "解析中",
  chunked: "已切分",
  embedding: "向量化",
  upserting: "写向量库",
  graph_extract: "图谱抽取",
  wiki_source: "文档概览",
  wiki_entity: "核心概念",
  wiki_linkify: "内链收敛",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

export const useKbJobsStore = defineStore("kbJobs", () => {
  const currentKbId = ref("");
  const jobs = ref<KbJobItem[]>([]);
  const loading = ref(false);
  const errorText = ref("");
  const dismissedIds = ref<Set<string>>(new Set());
  const cancellingId = ref<string | null>(null);

  // 各业务 Tab 订阅这些自增序号以在任务完成时自动刷新视图
  const sourcesCompletedSeq = ref(0);
  const graphCompletedSeq = ref(0);
  const wikiCompletedSeq = ref(0);

  let timer: ReturnType<typeof setTimeout> | null = null;
  let inFlight = false;
  let knownStatuses = new Map<string, string>();
  let seeded = false;

  const activeJobs = computed(() => jobs.value.filter((j) => ACTIVE_STATUSES.has(j.status)));

  const bannerJobs = computed(() => {
    const now = Date.now();
    return jobs.value.filter((j) => {
      if (dismissedIds.value.has(j.id)) return false;
      if (ACTIVE_STATUSES.has(j.status)) return true;
      const finishedMs = j.finished_at ? Date.parse(j.finished_at) : 0;
      return finishedMs > 0 && now - finishedMs <= RECENT_FINISH_WINDOW_MS;
    });
  });

  function clearTimer() {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  }

  function scheduleNext() {
    clearTimer();
    if (!currentKbId.value || activeJobs.value.length === 0) return;
    timer = setTimeout(() => {
      void refresh(true);
    }, POLL_INTERVAL_MS);
  }

  function applyJobs(items: KbJobItem[]) {
    const nextStatuses = new Map<string, string>();
    let bumpSources = false;
    let bumpGraph = false;
    let bumpWiki = false;

    for (const item of items) {
      nextStatuses.set(item.id, item.status);
      const prev = knownStatuses.get(item.id);
      if (seeded && prev && ACTIVE_STATUSES.has(prev) && !ACTIVE_STATUSES.has(item.status)) {
        if (item.job_type === "ingest" || item.job_type === "vector_reindex") {
          bumpSources = true;
          if (item.job_type === "ingest") bumpGraph = true;
        } else if (item.job_type === "graph_source" || item.job_type === "graph_rebuild") {
          bumpGraph = true;
          bumpSources = true;
        } else if (item.job_type === "wiki_ingest") {
          bumpWiki = true;
        }
      }
    }

    jobs.value = items;
    knownStatuses = nextStatuses;
    seeded = true;

    if (bumpSources) sourcesCompletedSeq.value += 1;
    if (bumpGraph) graphCompletedSeq.value += 1;
    if (bumpWiki) wikiCompletedSeq.value += 1;
  }

  async function refresh(silent = false) {
    const kbId = currentKbId.value;
    if (!kbId) return;
    if (silent && inFlight) return;
    inFlight = true;
    if (!silent) loading.value = true;
    try {
      const res = await listKbJobs(kbId, { limit: 20 });
      if (currentKbId.value !== kbId) return;
      errorText.value = "";
      applyJobs(res.items ?? []);
      scheduleNext();
    } catch (err) {
      if (!silent && currentKbId.value === kbId) {
        errorText.value = err instanceof Error ? err.message : "加载任务进度失败";
      }
    } finally {
      inFlight = false;
      if (!silent) loading.value = false;
    }
  }

  function start(kbId: string) {
    if (currentKbId.value === kbId && timer !== null) return;
    clearTimer();
    currentKbId.value = kbId;
    jobs.value = [];
    errorText.value = "";
    dismissedIds.value = new Set();
    knownStatuses = new Map();
    seeded = false;
    if (kbId) {
      void refresh(false);
    }
  }

  function stop() {
    clearTimer();
    currentKbId.value = "";
  }

  function trackJob(job?: KbJobItem | null) {
    if (!job || job.knowledge_base_id !== currentKbId.value) {
      void refresh(true);
      return;
    }
    const nextDismissed = new Set(dismissedIds.value);
    nextDismissed.delete(job.id);
    dismissedIds.value = nextDismissed;

    const existingIdx = jobs.value.findIndex((j) => j.id === job.id);
    if (existingIdx >= 0) {
      const copy = [...jobs.value];
      copy[existingIdx] = job;
      jobs.value = copy;
    } else {
      jobs.value = [job, ...jobs.value];
    }
    knownStatuses.set(job.id, job.status);
    seeded = true;
    scheduleNext();
    void refresh(true);
  }

  async function cancel(jobId: string): Promise<KbJobItem | null> {
    const kbId = currentKbId.value;
    if (!kbId) return null;
    cancellingId.value = jobId;
    try {
      const updated = await cancelKbJob(kbId, jobId);
      trackJob(updated);
      return updated;
    } finally {
      cancellingId.value = null;
    }
  }

  function dismiss(jobId: string) {
    const next = new Set(dismissedIds.value);
    next.add(jobId);
    dismissedIds.value = next;
  }

  function activeJobByType(jobType: string): KbJobItem | null {
    return activeJobs.value.find((j) => j.job_type === jobType) ?? null;
  }

  function activeJobForSource(sourceId: string): KbJobItem | null {
    return (
      activeJobs.value.find((j) => j.source_id === sourceId) ?? null
    );
  }

  return {
    currentKbId,
    jobs,
    loading,
    errorText,
    cancellingId,
    activeJobs,
    bannerJobs,
    sourcesCompletedSeq,
    graphCompletedSeq,
    wikiCompletedSeq,
    start,
    stop,
    refresh,
    trackJob,
    cancel,
    dismiss,
    activeJobByType,
    activeJobForSource,
  };
});
