<script setup lang="ts">
import { ref } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import { useAuthStore } from "@/stores/auth";
import {
  formatDurationSec,
  JOB_STAGE_LABEL,
  JOB_TYPE_LABEL,
  useKbJobsStore,
} from "@/stores/kbJobs";
import type { KbJobItem } from "@/types/api";

const kbJobs = useKbJobsStore();
const authStore = useAuthStore();
const historyVisible = ref(false);

function isActive(job: KbJobItem): boolean {
  return job.status === "queued" || job.status === "running";
}

function tagTheme(status: string): "primary" | "success" | "warning" | "danger" | "default" {
  if (status === "running" || status === "queued") return "primary";
  if (status === "completed") return "success";
  if (status === "partial_failed") return "warning";
  if (status === "failed") return "danger";
  return "default";
}

function progressStatus(status: string): "active" | "success" | "warning" | "error" | undefined {
  if (status === "running" || status === "queued") return "active";
  if (status === "completed") return "success";
  if (status === "partial_failed") return "warning";
  if (status === "failed") return "error";
  return undefined;
}

function statusLabel(status: string): string {
  switch (status) {
    case "queued":
      return "排队中";
    case "running":
      return "执行中";
    case "completed":
      return "已完成";
    case "partial_failed":
      return "部分失败";
    case "failed":
      return "失败";
    case "cancelled":
      return "已取消";
    default:
      return status;
  }
}

function metricText(job: KbJobItem): string {
  const m = job.metrics || {};
  const parts: string[] = [];
  if (job.total > 0) parts.push(`${job.current}/${job.total}`);
  if (typeof m.doc_index === "number" && typeof m.doc_total === "number" && m.doc_total > 0) {
    parts.push(`文档 ${m.doc_index}/${m.doc_total}`);
  }
  if (typeof m.entities === "number" && m.entities > 0) parts.push(`实体 ${m.entities}`);
  if (typeof m.relations === "number" && m.relations > 0) parts.push(`关系 ${m.relations}`);
  if (typeof m.failed_chunks === "number" && m.failed_chunks > 0) {
    parts.push(`跳过 ${m.failed_chunks} 块`);
  }
  if (typeof m.created_pages === "number" || typeof m.updated_pages === "number") {
    const c = Number(m.created_pages || 0);
    const u = Number(m.updated_pages || 0);
    if (c || u) parts.push(`新增 ${c} / 更新 ${u}`);
  }
  if (typeof m.failed_pages === "number" && m.failed_pages > 0) {
    parts.push(`失败 ${m.failed_pages} 页`);
  }
  const eta = formatDurationSec(m.eta_sec);
  if (isActive(job) && eta) parts.push(`预计剩余 ${eta}`);
  const elapsed = formatDurationSec(m.elapsed_sec);
  if (!isActive(job) && elapsed) parts.push(`耗时 ${elapsed}`);
  return parts.join(" · ");
}

function openHistory() {
  historyVisible.value = true;
  void kbJobs.refresh(false);
}

async function handleCancel(jobId: string) {
  try {
    const updated = await kbJobs.cancel(jobId);
    if (updated?.status === "cancelled") {
      MessagePlugin.success("任务已取消");
    } else {
      MessagePlugin.info("已发送取消信号，将在当前批次/切片结束后停止");
    }
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "取消任务失败");
  }
}
</script>

<template>
  <div v-if="kbJobs.errorText || kbJobs.bannerJobs.length || kbJobs.jobs.length" class="kb-jobs-wrap">
    <t-alert
      v-if="kbJobs.errorText"
      theme="warning"
      :message="`后台任务进度加载失败：${kbJobs.errorText}`"
      :class="{ 'jobs-alert': kbJobs.bannerJobs.length || kbJobs.jobs.length }"
    />
    <div v-if="kbJobs.bannerJobs.length" class="jobs-banner">
      <div class="jobs-banner-head">
        <span class="jobs-title">
          后台任务进度
          <t-tag v-if="kbJobs.activeJobs.length" size="small" theme="primary" variant="light">
            {{ kbJobs.activeJobs.length }} 进行中
          </t-tag>
        </span>
        <t-button size="small" variant="text" @click="openHistory">任务历史</t-button>
      </div>

      <div class="jobs-list">
        <div v-for="job in kbJobs.bannerJobs" :key="job.id" class="job-card">
          <div class="job-row-top">
            <div class="job-labels">
              <t-tag size="small" :theme="tagTheme(job.status)" variant="light">
                {{ JOB_TYPE_LABEL[job.job_type] || job.job_type }}
              </t-tag>
              <t-tag size="small" variant="outline">
                {{ JOB_STAGE_LABEL[job.stage] || job.stage }}
              </t-tag>
              <span class="job-msg">{{ job.message || statusLabel(job.status) }}</span>
            </div>

            <div class="job-actions">
              <span v-if="metricText(job)" class="job-meta">{{ metricText(job) }}</span>
              <t-button
                v-if="isActive(job) && authStore.canUpload"
                size="small"
                variant="text"
                theme="danger"
                :loading="kbJobs.cancellingId === job.id"
                :disabled="job.cancel_requested && job.status === 'running'"
                @click="handleCancel(job.id)"
              >
                {{ job.cancel_requested ? "取消中…" : "取消" }}
              </t-button>
              <t-button
                v-if="!isActive(job)"
                size="small"
                variant="text"
                @click="kbJobs.dismiss(job.id)"
              >
                关闭
              </t-button>
            </div>
          </div>

          <t-progress
            :percentage="job.percent"
            :status="progressStatus(job.status)"
            size="small"
            class="job-progress"
          />

          <div v-if="job.error_message" class="job-error">{{ job.error_message }}</div>
        </div>
      </div>
    </div>

    <div v-else-if="kbJobs.jobs.length" class="jobs-mini-bar">
      <t-button size="small" variant="text" @click="openHistory">查看近期任务历史 ({{ kbJobs.jobs.length }})</t-button>
    </div>

    <t-dialog
      v-model:visible="historyVisible"
      header="知识库后台任务历史（最近 20 条）"
      width="780px"
      :footer="false"
    >
      <div v-if="!kbJobs.jobs.length" class="hist-empty">暂无任务记录</div>
      <div v-else class="hist-list">
        <div v-for="job in kbJobs.jobs" :key="`h-${job.id}`" class="hist-row">
          <div class="job-row-top">
            <div class="job-labels">
              <t-tag size="small" :theme="tagTheme(job.status)" variant="light">
                {{ statusLabel(job.status) }}
              </t-tag>
              <t-tag size="small" variant="outline">
                {{ JOB_TYPE_LABEL[job.job_type] || job.job_type }}
              </t-tag>
              <span class="job-msg">{{ job.message || JOB_STAGE_LABEL[job.stage] || job.stage }}</span>
            </div>
            <span class="job-meta">
              {{ job.created_at ? job.created_at.slice(0, 19).replace("T", " ") : "" }}
            </span>
          </div>
          <div v-if="metricText(job)" class="hist-metrics">{{ metricText(job) }}</div>
          <div v-if="job.error_message" class="job-error">{{ job.error_message }}</div>
        </div>
      </div>
    </t-dialog>
  </div>
</template>

<style scoped lang="less">
.kb-jobs-wrap {
  margin-bottom: 12px;
}
.jobs-alert {
  margin-bottom: 8px;
}
.jobs-banner {
  border: 1px solid var(--rh-hairline-strong);
  border-top: 3px solid var(--rh-orange);
  background: var(--rh-card);
  padding: 10px 14px;
}
.jobs-banner-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.jobs-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 800;
  color: var(--td-text-color-primary);
}
.jobs-list,
.hist-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.job-card,
.hist-row {
  padding: 8px 10px;
  background: var(--td-bg-color-secondarycontainer);
  border: 1px solid var(--td-component-stroke);
}
.job-row-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.job-labels {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
  flex: 1;
}
.job-msg {
  font-size: 12.5px;
  color: var(--td-text-color-primary);
  overflow-wrap: anywhere;
}
.job-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.job-meta,
.hist-metrics {
  font-size: 12px;
  color: var(--td-text-color-secondary);
}
.hist-metrics {
  margin-top: 4px;
}
.job-progress {
  margin-top: 6px;
}
.job-error {
  margin-top: 4px;
  font-size: 12px;
  color: var(--td-error-color);
  overflow-wrap: anywhere;
}
.jobs-mini-bar {
  display: flex;
  justify-content: flex-end;
}
.hist-empty {
  padding: 24px;
  text-align: center;
  color: var(--td-text-color-placeholder);
}
</style>
