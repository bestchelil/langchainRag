<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import {
  deleteSource,
  getUploadLimits,
  listSources,
  rebuildSourceGraph,
  retrySource,
  uploadUnifiedSource,
} from "@/api/knowledge-base";
import EmptyState from "@/components/EmptyState.vue";
import StatusBadge from "@/components/StatusBadge.vue";
import { useAuthStore } from "@/stores/auth";
import { JOB_STAGE_LABEL, useKbJobsStore } from "@/stores/kbJobs";
import type { KbJobItem, KnowledgeSourceItem } from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{ kbId: string }>();
const emit = defineEmits<{ inspectSource: [sourceId: string] }>();

const authStore = useAuthStore();
const kbJobsStore = useKbJobsStore();

function activeJobFor(sourceId: string): KbJobItem | null {
  return kbJobsStore.activeJobForSource(sourceId);
}

function sourceJobLabel(job: KbJobItem): string {
  const stage = JOB_STAGE_LABEL[job.stage] || job.stage;
  if (job.total > 0) return `${stage} ${job.current}/${job.total} (${job.percent}%)`;
  return `${stage} (${job.percent}%)`;
}
const sources = ref<KnowledgeSourceItem[]>([]);
const loading = ref(false);
const errorText = ref("");
const offset = ref(0);
const pageSize = 50;
let pollTimer: ReturnType<typeof setTimeout> | null = null;

// 统一多格式上传对话框
const uploadOpen = ref(false);
const engine = ref<string>("");
// 大文档默认走 Celery 后台异步处理，避免同步上传阻塞请求且可实时轮询状态
const asyncProcess = ref(true);
const pickedFile = ref<File | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);
const uploading = ref(false);
const retryingId = ref<string | null>(null);
const rebuildingGraphId = ref<string | null>(null);
const DEFAULT_MAX_UPLOAD_MB = 50;
const maxUploadMb = ref(DEFAULT_MAX_UPLOAD_MB);
const maxUploadBytes = ref(DEFAULT_MAX_UPLOAD_MB * 1024 * 1024);

const IN_PROGRESS_STATUSES = new Set(["pending", "parsing", "indexing", "processing", "deleting"]);
let pollInFlight = false;

function clearPoll() {
  if (pollTimer !== null) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function schedulePollIfNeeded() {
  clearPoll();
  if (
    sources.value.some(
      (s) =>
        (s.status && IN_PROGRESS_STATUSES.has(s.status)) || s.graph_status === "building",
    )
  ) {
    pollTimer = setTimeout(() => {
      void loadSources(offset.value, true);
    }, 2500);
  }
}

async function loadSources(nextOffset = 0, silent = false) {
  if (silent && (loading.value || pollInFlight)) return;
  if (silent) {
    pollInFlight = true;
  } else {
    loading.value = true;
  }
  errorText.value = "";
  try {
    sources.value = await listSources(props.kbId, nextOffset, pageSize, true);
    offset.value = nextOffset;
    schedulePollIfNeeded();
  } catch (err) {
    if (!silent) {
      errorText.value = err instanceof ApiError ? err.message : "加载来源列表失败";
    }
  } finally {
    if (silent) {
      pollInFlight = false;
    } else {
      loading.value = false;
    }
  }
}

async function loadUploadLimits() {
  try {
    const limits = await getUploadLimits();
    if (limits.max_upload_size_bytes > 0) {
      maxUploadBytes.value = limits.max_upload_size_bytes;
      maxUploadMb.value = limits.max_upload_size_mb;
    }
  } catch {
    // 保持默认 50 MiB，最终仍以后端 413 校验为准
  }
}

function validateFileSize(file: File): boolean {
  if (file.size <= maxUploadBytes.value) return true;
  MessagePlugin.error(`「${file.name}」大小不能超过 ${maxUploadMb.value} MiB`);
  return false;
}

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0] ?? null;
  if (file && !validateFileSize(file)) {
    pickedFile.value = null;
    input.value = "";
    return;
  }
  pickedFile.value = file;
}

async function submitUpload() {
  const file = pickedFile.value;
  if (!file) {
    MessagePlugin.warning("请先选择文件");
    return;
  }
  if (!validateFileSize(file)) return;
  uploading.value = true;
  try {
    const res = await uploadUnifiedSource(props.kbId, file, {
      engine: engine.value || undefined,
      asyncProcess: asyncProcess.value,
    });
    if (asyncProcess.value && res.status !== "ready") {
      MessagePlugin.info(`「${res.filename}」已进入后台队列 (${res.status})，可在顶部进度条实时查看`);
      void kbJobsStore.refresh(true);
    } else {
      MessagePlugin.success(
        `已上传「${res.filename}」(${res.parent_count} 父块 / ${res.child_count} 子块 / 索引 ${res.indexed_count})`,
      );
    }
    uploadOpen.value = false;
    pickedFile.value = null;
    if (fileInput.value) fileInput.value.value = "";
    await loadSources(0);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "上传失败");
  } finally {
    uploading.value = false;
  }
}

async function handleRetry(source: KnowledgeSourceItem) {
  retryingId.value = source.id;
  try {
    const res = await retrySource(props.kbId, source.id, { asyncProcess: true });
    const label = source.status === "chunked" ? "已提交继续向量化" : "已提交后台重试";
    MessagePlugin.info(`${label}「${source.filename}」(${res.status})，可在顶部进度条实时查看`);
    void kbJobsStore.refresh(true);
    await loadSources(offset.value);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "重试失败");
  } finally {
    retryingId.value = null;
  }
}

async function handleRebuildSourceGraph(source: KnowledgeSourceItem) {
  rebuildingGraphId.value = source.id;
  try {
    const res = await rebuildSourceGraph(props.kbId, source.id);
    if (res.job) kbJobsStore.trackJob(res.job);
    else void kbJobsStore.refresh(true);
    MessagePlugin.info(
      res.already_running
        ? `「${source.filename}」已在构建图谱，已接入实时进度`
        : `已提交「${source.filename}」图谱后台重建，可在顶部查看实时进度`,
    );
    await loadSources(offset.value);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "提交图谱重建失败");
  } finally {
    rebuildingGraphId.value = null;
  }
}

function confirmDelete(source: KnowledgeSourceItem) {
  const dlg = DialogPlugin.confirm({
    header: "删除来源文档",
    body: `确定删除「${source.filename}」吗？关联分块、本地资产、图谱引用和隔离向量将被同步清理。`,
    theme: "danger",
    confirmBtn: { content: "删除", theme: "danger" },
    onConfirm: async () => {
      try {
        await deleteSource(props.kbId, source.id);
        MessagePlugin.success(`已删除「${source.filename}」`);
        dlg.destroy();
        await loadSources(offset.value);
      } catch (err) {
        MessagePlugin.error(err instanceof ApiError ? err.message : "删除失败");
      }
    },
  });
}

watch(
  () => [kbJobsStore.sourcesCompletedSeq, kbJobsStore.graphCompletedSeq],
  () => {
    void loadSources(offset.value, true);
  },
);

onMounted(() => {
  void loadSources(0);
  void loadUploadLimits();
});
onBeforeUnmount(() => clearPoll());
</script>

<template>
  <div class="doc-tab">
    <div class="toolbar">
      <span class="toolbar-info">共 {{ sources.length }} 个来源（当前页偏移 {{ offset }}）</span>
      <div class="toolbar-actions">
        <t-button variant="outline" :loading="loading" @click="loadSources(offset)">
          <template #icon><t-icon name="refresh" /></template>
          刷新
        </t-button>
        <t-button theme="primary" @click="uploadOpen = true">
          <template #icon><t-icon name="upload" /></template>
          上传文档
        </t-button>
      </div>
    </div>

    <t-alert v-if="errorText" theme="error" :message="errorText" class="mb-12" />

    <EmptyState
      v-else-if="!loading && sources.length === 0"
      icon="file-add"
      title="当前知识库还没有文档"
      description="支持 .pdf / .docx / .txt / .md / .xlsx 多格式解析、父子切片与隔离向量入库"
    >
      <t-button theme="primary" @click="uploadOpen = true">立即上传</t-button>
    </EmptyState>

    <div v-else class="table-card">
      <table class="wk-table">
        <thead>
          <tr>
            <th>文件名</th>
            <th>来源引擎</th>
            <th>分块 / 向量</th>
            <th>状态</th>
            <th>ID</th>
            <th class="col-act">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="src in sources" :key="src.id">
            <td class="cell-name">{{ src.filename }}</td>
            <td>
              <t-tag size="small" variant="outline">{{ src.parser_engine || src.source_type || "upload" }}</t-tag>
            </td>
            <td class="mono tabular-nums">
              {{ src.parent_count ?? 0 }}P / {{ src.child_count ?? 0 }}C · {{ src.indexed_chunk_count ?? 0 }} vec
            </td>
            <td>
              <div class="status-cell">
                <StatusBadge :status="src.status || 'ready'" />
                <StatusBadge
                  v-if="src.graph_status && src.graph_status !== 'none'"
                  :status="src.graph_status"
                  :overrides="{
                    ready: { label: '图谱已就绪', kind: 'success' },
                    failed: { label: '图谱失败', kind: 'warning' },
                  }"
                />
              </div>
              <div v-if="activeJobFor(src.id)" class="inline-job-prog">
                <div class="inline-job-text">{{ sourceJobLabel(activeJobFor(src.id)!) }}</div>
                <t-progress
                  :percentage="activeJobFor(src.id)!.percent"
                  status="active"
                  size="small"
                  :label="false"
                />
              </div>
              <div v-if="src.error_message" class="err-msg">
                <span v-if="src.failed_stage">[{{ src.failed_stage }}] </span>{{ src.error_message }}
              </div>
              <div v-if="src.graph_error" class="err-msg">
                [graph] {{ src.graph_error }}
              </div>
            </td>
            <td class="mono cell-id" :title="src.id">{{ src.id.slice(0, 10) }}</td>
            <td class="col-act">
              <t-space size="small">
                <t-button size="small" variant="text" theme="primary" @click="emit('inspectSource', src.id)">查看分块</t-button>
                <t-button
                  v-if="authStore.canUpload && (src.status === 'failed' || src.status === 'chunked')"
                  size="small"
                  variant="text"
                  theme="warning"
                  :loading="retryingId === src.id"
                  @click="handleRetry(src)"
                >
                  {{ src.status === "chunked" ? "继续向量化" : "重试" }}
                </t-button>
                <t-button
                  v-if="authStore.canUpload && src.status === 'ready' && src.graph_status === 'failed'"
                  size="small"
                  variant="text"
                  theme="warning"
                  :loading="rebuildingGraphId === src.id"
                  @click="handleRebuildSourceGraph(src)"
                >
                  重建图谱
                </t-button>
                <t-button v-if="authStore.canUpload" size="small" variant="text" theme="danger" @click="confirmDelete(src)">删除</t-button>
              </t-space>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="pager">
      <t-button size="small" variant="outline" :disabled="loading || offset === 0" @click="loadSources(Math.max(0, offset - pageSize))">
        上一页
      </t-button>
      <t-button size="small" variant="outline" :disabled="loading || sources.length < pageSize" @click="loadSources(offset + pageSize)">
        下一页
      </t-button>
    </div>

    <t-dialog
      v-model:visible="uploadOpen"
      header="上传知识库文档"
      width="500px"
      :confirm-btn="{ content: '开始上传并入库', loading: uploading, disabled: !pickedFile }"
      @confirm="submitUpload"
    >
      <t-form label-align="top">
        <t-form-item label="解析引擎（可选，留空按服务端默认）">
          <t-select v-model="engine" clearable placeholder="自动（docreader / 本地兜底）">
            <t-option value="builtin" label="WeKnora builtin" />
            <t-option value="opendataloader" label="OpenDataLoader" />
            <t-option value="local" label="本地引擎 (local)" />
          </t-select>
        </t-form-item>
        <t-form-item>
          <t-checkbox v-model="asyncProcess">提交后由 Celery 后台异步完成解析与向量化处理</t-checkbox>
        </t-form-item>

        <t-form-item label="选择文件">
          <div class="drop-area" @click="fileInput?.click()">
            <t-icon name="upload" size="20px" />
            <span v-if="pickedFile">{{ pickedFile.name }} ({{ (pickedFile.size / 1024).toFixed(1) }} KiB)</span>
            <span v-else>
              点击选择文档（.pdf / .docx / .txt / .md / .xlsx / .html / 图片，单文件不超过 {{ maxUploadMb }} MiB）
            </span>
          </div>
          <input
            ref="fileInput"
            type="file"
            class="hidden-file"
            accept=".pdf,.docx,.txt,.md,.markdown,.xlsx,.xlsm,.html,.htm,.png,.jpg,.jpeg,.webp"
            @change="onFileChange"
          />
        </t-form-item>
      </t-form>
    </t-dialog>
  </div>
</template>

<style scoped lang="less">
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 14px;
  gap: 12px;
  flex-wrap: wrap;
}
.toolbar-info {
  font-family: var(--app-font-family-mono);
  font-size: 11.5px;
  color: var(--td-text-color-secondary);
}
.toolbar-actions {
  display: flex;
  gap: 8px;
}
.mb-12 {
  margin-bottom: 12px;
}
.table-card {
  border-top: 2px solid var(--rh-ink);
  background: var(--rh-card);
  border-bottom: 1px solid var(--rh-hairline-strong);
  overflow-x: auto;
}
.wk-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  th {
    text-align: left;
    padding: 11px 14px;
    font-family: var(--app-font-family-mono);
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.05em;
    color: #f2f0eb;
    background: #111214;
    white-space: nowrap;
  }
  td {
    padding: 12px 14px;
    border-bottom: 1px solid var(--rh-hairline);
    vertical-align: middle;
  }
  tbody tr {
    transition: background-color 120ms ease;
    &:hover {
      background: var(--rh-accent-soft);
    }
  }
  tr:last-child td {
    border-bottom: 0;
  }
}
.cell-name {
  font-weight: 700;
  color: var(--td-text-color-primary);
}
.cell-id {
  white-space: nowrap;
}
.mono {
  font-family: var(--app-font-family-mono);
  font-size: 11.5px;
  color: var(--td-text-color-placeholder);
}
.col-act { text-align: right; white-space: nowrap; }
.status-cell { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.inline-job-prog { margin-top: 6px; min-width: 140px; max-width: 220px; }
.inline-job-text { font-size: 11px; color: var(--td-text-color-secondary); margin-bottom: 2px; }
.err-msg { font-size: 12px; color: var(--td-error-color); margin-top: 2px; overflow-wrap: anywhere; }
.pager { margin-top: 16px; display: flex; justify-content: center; gap: 10px; }
.drop-area {
  width: 100%;
  min-width: 0;
  padding: 18px;
  border: 1.5px dashed var(--td-component-border);
  background: var(--td-bg-color-secondarycontainer);
  display: flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  color: var(--td-text-color-secondary);
  word-break: break-word;
  :deep(.t-icon) {
    flex-shrink: 0;
  }
  &:hover {
    border-color: var(--rh-ink);
    background: var(--rh-accent-soft);
    color: var(--rh-ink);
  }
}
.hidden-file { display: none; }
</style>
