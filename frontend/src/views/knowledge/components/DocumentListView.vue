<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import { deleteSource, listSources, retrySource, uploadUnifiedSource } from "@/api/knowledge-base";
import EmptyState from "@/components/EmptyState.vue";
import StatusBadge from "@/components/StatusBadge.vue";
import { useAuthStore } from "@/stores/auth";
import type { KnowledgeSourceItem } from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{ kbId: string }>();
const emit = defineEmits<{ inspectSource: [sourceId: string] }>();

const authStore = useAuthStore();
const sources = ref<KnowledgeSourceItem[]>([]);
const loading = ref(false);
const errorText = ref("");
const offset = ref(0);
const pageSize = 50;
let pollTimer: ReturnType<typeof setTimeout> | null = null;

// 统一多格式上传对话框
const uploadOpen = ref(false);
const engine = ref<string>("");
const asyncProcess = ref(false);
const pickedFile = ref<File | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);
const uploading = ref(false);
const retryingId = ref<string | null>(null);

const IN_PROGRESS_STATUSES = new Set(["pending", "parsing", "chunked", "indexing", "processing"]);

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
  if (!silent) loading.value = true;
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
    if (!silent) loading.value = false;
  }
}

function onFileChange(e: Event) {
  pickedFile.value = (e.target as HTMLInputElement).files?.[0] ?? null;
}

async function submitUpload() {
  const file = pickedFile.value;
  if (!file) {
    MessagePlugin.warning("请先选择文件");
    return;
  }
  uploading.value = true;
  try {
    const res = await uploadUnifiedSource(props.kbId, file, {
      engine: engine.value || undefined,
      asyncProcess: asyncProcess.value,
    });
    if (asyncProcess.value && res.status !== "ready") {
      MessagePlugin.info(`「${res.filename}」已进入后台队列 (${res.status})，将自动刷新进度`);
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
    const res = await retrySource(props.kbId, source.id, { asyncProcess: false });
    MessagePlugin.success(`重试完成「${source.filename}」(${res.status})`);
    await loadSources(offset.value);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "重试失败");
  } finally {
    retryingId.value = null;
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

onMounted(() => void loadSources(0));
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
            <th>来源类型</th>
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
            <td class="mono">
              {{ src.parent_count ?? 0 }}P / {{ src.child_count ?? 0 }}C · {{ src.indexed_chunk_count ?? 0 }}vec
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
              <div v-if="src.error_message" class="err-msg">
                <span v-if="src.failed_stage">[{{ src.failed_stage }}] </span>{{ src.error_message }}
              </div>
              <div v-if="src.graph_error" class="err-msg">
                [graph] {{ src.graph_error }}
              </div>
            </td>
            <td class="mono">{{ src.id }}</td>
            <td class="col-act">
              <t-space size="small">
                <t-button size="small" variant="text" @click="emit('inspectSource', src.id)">查看分块</t-button>
                <t-button
                  v-if="authStore.canUpload && src.status === 'failed'"
                  size="small"
                  variant="text"
                  theme="warning"
                  :loading="retryingId === src.id"
                  @click="handleRetry(src)"
                >
                  重试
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
      <t-form layout="vertical">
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
            <span v-else>点击选择文档（.pdf / .docx / .txt / .md / .xlsx / .html / 图片）</span>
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
  font-size: 13px;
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
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-lg);
  background: var(--td-bg-color-container);
  overflow-x: auto;
}
.wk-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  th {
    text-align: left;
    padding: 10px 14px;
    font-size: 12px;
    color: var(--td-text-color-secondary);
    background: var(--td-bg-color-secondarycontainer);
    border-bottom: 1px solid var(--td-component-stroke);
  }
  td {
    padding: 10px 14px;
    border-bottom: 1px solid var(--td-component-stroke);
  }
  tr:last-child td {
    border-bottom: none;
  }
}
.cell-name { font-weight: 600; }
.mono { font-family: var(--app-font-family-mono); font-size: 12px; color: var(--td-text-color-placeholder); }
.col-act { text-align: right; }
.status-cell { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.err-msg { font-size: 12px; color: var(--td-error-color); margin-top: 2px; }
.pager { margin-top: 14px; display: flex; justify-content: center; gap: 10px; }
.drop-area {
  width: 100%;
  padding: 16px;
  border: 1.5px dashed var(--td-component-border);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  display: flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  color: var(--td-text-color-secondary);
  &:hover {
    border-color: var(--td-brand-color);
    color: var(--td-brand-color);
  }
}
.hidden-file { display: none; }
</style>
