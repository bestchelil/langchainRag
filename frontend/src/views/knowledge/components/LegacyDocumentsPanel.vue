<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import {
  deleteDocument,
  getDocument,
  getDocumentCapabilities,
  listDocuments,
  purgeDeletedDocuments,
  uploadDocumentsBatch,
} from "@/api/documents";
import EmptyState from "@/components/EmptyState.vue";
import StatusBadge from "@/components/StatusBadge.vue";
import { useAuthStore } from "@/stores/auth";
import type { DocumentCapabilities, DocumentOut } from "@/types/api";
import { ApiError } from "@/utils/request";
import { validateUploadFiles } from "@/utils/validation";

const auth = useAuthStore();

const documents = ref<DocumentOut[]>([]);
const loading = ref(false);
const loadError = ref("");
const page = ref(0);
const PAGE_SIZE = 20;
const hasMore = ref(false);
const docQuery = ref("");
const capabilities = ref<DocumentCapabilities | null>(null);
const capabilitiesError = ref("");
const watchedDocuments = new Map<string, DocumentOut>();

const maxUploadMb = computed(() => capabilities.value?.max_upload_size_mb ?? 0);
const allowedExtensions = computed(() => capabilities.value?.allowed_extensions ?? []);
const fileAccept = computed(() => allowedExtensions.value.join(","));

const filteredDocuments = computed(() => {
  const q = docQuery.value.trim().toLowerCase();
  if (!q) return documents.value;
  return documents.value.filter(
    (d) => d.filename.toLowerCase().includes(q) || (d.topic ?? "").toLowerCase().includes(q),
  );
});

async function load(reset = false) {
  if (loading.value) return;
  loading.value = true;
  loadError.value = "";
  try {
    const nextPage = reset ? 0 : page.value + 1;
    const { items } = await listDocuments({ limit: PAGE_SIZE, offset: nextPage * PAGE_SIZE });
    documents.value = reset ? items : [...documents.value, ...items];
    page.value = nextPage;
    hasMore.value = items.length === PAGE_SIZE;
    for (const doc of items) {
      if (["pending", "processing"].includes(doc.status)) watchedDocuments.set(doc.id, doc);
    }
  } catch (err) {
    loadError.value = err instanceof ApiError ? err.message : "加载文档列表失败";
  } finally {
    loading.value = false;
  }
}

async function loadCapabilities() {
  capabilitiesError.value = "";
  try {
    capabilities.value = await getDocumentCapabilities();
  } catch (err) {
    capabilitiesError.value = err instanceof ApiError ? err.message : "获取上传限制失败";
  }
}

// 后台处理状态轮询
const monitoring = ref(false);
const processingNotice = ref("");
let disposed = false;
let polling = false;
const pollTimers = new Map<number, () => void>();

onUnmounted(() => {
  disposed = true;
  for (const [timer, resolve] of pollTimers) {
    window.clearTimeout(timer);
    resolve();
  }
  pollTimers.clear();
});

async function monitorDocuments() {
  if (polling || disposed) return;
  polling = true;
  monitoring.value = true;
  processingNotice.value = "正在跟踪后台处理状态…";
  const deadline = Date.now() + 15 * 60_000;
  try {
    while (!disposed) {
      const pending = [...watchedDocuments.values()];
      if (!pending.length) {
        processingNotice.value = "";
        break;
      }
      const results = await Promise.all(pending.map((doc) => getDocument(doc.id)));
      if (disposed) break;
      for (const doc of results) {
        if (["pending", "processing"].includes(doc.status)) watchedDocuments.set(doc.id, doc);
        else watchedDocuments.delete(doc.id);
      }
      documents.value = documents.value.map(
        (doc) => results.find((r) => r.id === doc.id) ?? doc,
      );
      if (results.every((doc) => !["pending", "processing"].includes(doc.status))) continue;
      if (Date.now() >= deadline) {
        processingNotice.value = "状态跟踪超时，后台任务可能仍在处理中，请手动刷新检查。";
        break;
      }
      await new Promise<void>((resolve) => {
        const timer = window.setTimeout(() => {
          pollTimers.delete(timer);
          resolve();
        }, 2000);
        pollTimers.set(timer, resolve);
      });
    }
  } catch (err) {
    if (!disposed) {
      processingNotice.value = `状态跟踪中断：${err instanceof ApiError ? err.message : "网络异常"}`;
    }
  } finally {
    polling = false;
    monitoring.value = false;
  }
}

async function refreshStatus() {
  await load(true);
  if (!loadError.value) void monitorDocuments();
}

// 上传弹窗
const uploadOpen = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
const pickedFiles = ref<File[]>([]);
const pickedError = ref("");
const topic = ref("");
const effectiveDate = ref("");
const submitting = ref(false);

function openUpload() {
  uploadOpen.value = true;
  pickedFiles.value = [];
  pickedError.value = "";
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement;
  pickedError.value = "";
  const files = Array.from(input.files ?? []);
  if (!files.length) {
    pickedFiles.value = [];
    return;
  }
  if (!capabilities.value) {
    pickedError.value = "尚未获取上传限制";
    input.value = "";
    return;
  }
  pickedError.value = validateUploadFiles(files, capabilities.value);
  if (pickedError.value) {
    pickedFiles.value = [];
    input.value = "";
    return;
  }
  pickedFiles.value = files;
}

async function onSubmitUpload() {
  if (submitting.value || !capabilities.value) return;
  pickedError.value = validateUploadFiles(pickedFiles.value, capabilities.value);
  if (pickedError.value) return;
  submitting.value = true;
  try {
    const result = await uploadDocumentsBatch(pickedFiles.value, {
      topic: topic.value.trim() || undefined,
      effectiveDate: effectiveDate.value || undefined,
    });
    uploadOpen.value = false;
    await load(true);
    const failed = result.results.filter((r) => r.status !== "success");
    if (result.succeeded === 0) {
      MessagePlugin.error(`上传未成功：${failed.map((r) => `${r.filename}(${r.error ?? r.status})`).join("；")}`);
    } else if (failed.length === 0) {
      MessagePlugin.success(`已上传 ${result.succeeded} 份文档，正在后台处理…`);
    } else {
      MessagePlugin.warning(`成功 ${result.succeeded} 份，失败 ${result.failed} 份`);
    }
    for (const r of result.results) {
      if (r.status === "success" && r.document) watchedDocuments.set(r.document.id, r.document);
    }
    if (result.succeeded) void monitorDocuments();
  } catch (err) {
    pickedError.value = err instanceof ApiError ? err.message : "上传失败";
  } finally {
    submitting.value = false;
  }
}

// 删除与清除
const confirmTarget = ref<DocumentOut | null>(null);
const deletingId = ref<string | null>(null);
const purgeOpen = ref(false);
const purging = ref(false);
const purgeConfirmText = ref("");

async function onConfirmDelete() {
  const target = confirmTarget.value;
  if (!target || deletingId.value) return;
  deletingId.value = target.id;
  try {
    await deleteDocument(target.id);
    MessagePlugin.success(`已删除「${target.filename}」`);
    confirmTarget.value = null;
    void load(true);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "删除失败");
  } finally {
    deletingId.value = null;
  }
}

async function onConfirmPurge() {
  if (!auth.canDelete || purging.value || purgeConfirmText.value.trim() !== "清除") return;
  purging.value = true;
  try {
    const { deleted_count } = await purgeDeletedDocuments();
    MessagePlugin.success(deleted_count ? `已彻底清除 ${deleted_count} 份已删除文档` : "没有需要清除的已删除文档");
    purgeOpen.value = false;
    purgeConfirmText.value = "";
    void load(true);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "清除失败");
  } finally {
    purging.value = false;
  }
}

function formatType(ct: string) {
  const map: Record<string, string> = {
    "application/pdf": "PDF",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "DOCX",
    "text/plain": "TXT",
  };
  return map[ct] ?? ct;
}

function formatDate(v: string) {
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? v : d.toLocaleString("zh-CN");
}

onMounted(() => {
  void refreshStatus();
  void loadCapabilities();
});
</script>

<template>
  <div class="legacy-docs">
    <div class="toolbar">
      <div class="toolbar-left">
        <t-input v-model="docQuery" clearable placeholder="筛选文件名或主题…" class="search-box">
          <template #prefix-icon><t-icon name="search" /></template>
        </t-input>
        <span v-if="processingNotice" class="poll-note">{{ processingNotice }}</span>
      </div>
      <div class="toolbar-right">
        <t-button variant="outline" :loading="loading || monitoring" @click="refreshStatus">
          <template #icon><t-icon name="refresh" /></template>
          刷新状态
        </t-button>
        <t-button v-if="auth.canDelete" variant="outline" theme="danger" @click="purgeOpen = true">
          清除已删除文档
        </t-button>
        <t-button v-if="auth.canUpload" theme="primary" @click="openUpload">
          <template #icon><t-icon name="upload" /></template>
          批量上传文档
        </t-button>
      </div>
    </div>

    <t-alert v-if="loadError" theme="error" :message="loadError" class="mb-12">
      <template #operation>
        <t-button variant="text" size="small" @click="load(true)">重试</t-button>
      </template>
    </t-alert>

    <EmptyState
      v-else-if="!loading && filteredDocuments.length === 0"
      icon="file"
      :title="docQuery ? '没有匹配的文档' : '还没有文档'"
      :description="auth.canUpload ? '点击右上角「批量上传文档」导入 PDF / DOCX / TXT 文档' : '请联系上传员或管理员导入文档'"
    />

    <div v-else class="table-card">
      <table class="wk-table">
        <thead>
          <tr>
            <th>文件名</th>
            <th>主题</th>
            <th>类型</th>
            <th>状态</th>
            <th>分块数</th>
            <th>上传时间</th>
            <th v-if="auth.canDelete" class="col-act">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="doc in filteredDocuments" :key="doc.id">
            <td class="cell-name" :title="doc.filename">{{ doc.filename }}</td>
            <td><t-tag v-if="doc.topic" size="small" variant="light">{{ doc.topic }}</t-tag><span v-else>—</span></td>
            <td><t-tag size="small" variant="outline">{{ formatType(doc.content_type) }}</t-tag></td>
            <td>
              <StatusBadge :status="doc.status" />
              <div v-if="doc.status === 'failed'" class="err-msg">
                {{ doc.error_message || "处理失败，请检查后台日志" }}
              </div>
            </td>
            <td class="mono">{{ doc.chunk_count }}</td>
            <td class="time">{{ formatDate(doc.created_at) }}</td>
            <td v-if="auth.canDelete" class="col-act">
              <t-button size="small" variant="text" theme="danger" @click="confirmTarget = doc">删除</t-button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="hasMore && !loadError" class="load-more">
      <t-button variant="outline" :loading="loading" @click="load(false)">加载更多</t-button>
    </div>

    <!-- 批量上传对话框 -->
    <t-dialog
      v-model:visible="uploadOpen"
      header="批量上传文档（主 RAG 链路）"
      width="500px"
      :confirm-btn="{ content: '开始上传', loading: submitting, disabled: !capabilities || !pickedFiles.length }"
      @confirm="onSubmitUpload"
    >
      <t-form layout="vertical">
        <t-form-item :label="capabilities ? `选择文件（${allowedExtensions.join(' / ')}，≤${maxUploadMb} MiB，最多 ${capabilities.max_batch_files} 份）` : '正在加载上传限制…'">
          <div class="drop-area" @click="fileInput?.click()">
            <t-icon name="upload" size="22px" />
            <span v-if="pickedFiles.length">已选择 {{ pickedFiles.length }} 个文件：{{ pickedFiles.map(f => f.name).join('、') }}</span>
            <span v-else>点击选择本地文件</span>
          </div>
          <input ref="fileInput" type="file" :accept="fileAccept" multiple class="hidden-file" @change="onFileChange" />
          <p v-if="capabilitiesError" class="err-msg">{{ capabilitiesError }}</p>
          <p v-if="pickedError" class="err-msg">{{ pickedError }}</p>
        </t-form-item>
        <t-form-item label="主题（可选）">
          <t-input v-model="topic" placeholder="如：ESP32 硬件参考" />
        </t-form-item>
        <t-form-item label="生效日期（可选）">
          <t-input v-model="effectiveDate" type="date" />
        </t-form-item>
      </t-form>
    </t-dialog>

    <!-- 删除确认 -->
    <t-dialog
      :visible="!!confirmTarget"
      header="确认删除"
      width="420px"
      :confirm-btn="{ content: '确认删除', theme: 'danger', loading: !!deletingId }"
      @confirm="onConfirmDelete"
      @close="confirmTarget = null"
    >
      确定要删除「<strong>{{ confirmTarget?.filename }}</strong>」吗？删除后关联分块和 Milvus 向量将一并移除。
    </t-dialog>

    <!-- 彻底清除 -->
    <t-dialog
      v-model:visible="purgeOpen"
      header="彻底清除已删除文档"
      width="440px"
      :confirm-btn="{ content: '彻底清除', theme: 'danger', loading: purging, disabled: purgeConfirmText.trim() !== '清除' }"
      @confirm="onConfirmPurge"
    >
      <p class="purge-desc">将立即物理清除所有已软删除的文档记录、分块、Milvus 向量与源文件，操作不可撤销。</p>
      <t-input v-model="purgeConfirmText" placeholder="请输入「清除」以确认" />
    </t-dialog>
  </div>
</template>

<style scoped lang="less">
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}
.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.search-box {
  width: 260px;
}
.poll-note {
  font-size: 12.5px;
  color: var(--td-brand-color);
  font-weight: 500;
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
    padding: 11px 14px;
    font-size: 12px;
    font-weight: 600;
    color: var(--td-text-color-secondary);
    border-bottom: 1px solid var(--td-component-stroke);
    background: var(--td-bg-color-secondarycontainer);
  }
  td {
    padding: 11px 14px;
    border-bottom: 1px solid var(--td-component-stroke);
    vertical-align: middle;
  }
  tr:last-child td {
    border-bottom: none;
  }
}
.cell-name {
  font-weight: 600;
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mono {
  font-family: var(--app-font-family-mono);
}
.time {
  color: var(--td-text-color-secondary);
  white-space: nowrap;
}
.col-act {
  text-align: right;
}
.err-msg {
  margin-top: 4px;
  font-size: 12px;
  color: var(--td-error-color);
}
.load-more {
  margin-top: 16px;
  display: flex;
  justify-content: center;
}
.drop-area {
  width: 100%;
  padding: 18px;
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
.hidden-file {
  display: none;
}
.purge-desc {
  margin: 0 0 12px;
  font-size: 13px;
  color: var(--td-text-color-secondary);
}
</style>
