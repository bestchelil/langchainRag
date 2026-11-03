<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";

import { ApiError } from "@/shared/http/client";
import {
  deleteDocument,
  getDocument,
  listDocuments,
  purgeDeletedDocuments,
  uploadDocumentsBatch,
} from "@/modules/documents/api";
import { useAuthStore } from "@/modules/auth/store";
import { useToastStore } from "@/shared/stores/toast";
import AppModal from "@/shared/components/AppModal.vue";
import StatusBadge from "@/shared/components/StatusBadge.vue";
import type { DocumentOut } from "@/shared/types/api";

const auth = useAuthStore();
const toast = useToastStore();

// ===== 列表状态 =====
const documents = ref<DocumentOut[]>([]);
const loading = ref(false);
const loadError = ref("");
const page = ref(0);
const PAGE_SIZE = 20;
const hasMore = computed(() => documents.value.length === (page.value + 1) * PAGE_SIZE);

async function load(reset = false) {
  if (loading.value) return;
  loading.value = true;
  loadError.value = "";
  try {
    if (reset) page.value = 0;
    const { items } = await listDocuments({
      limit: PAGE_SIZE,
      offset: page.value * PAGE_SIZE,
    });
    documents.value = reset ? items : [...documents.value, ...items];
  } catch (err) {
    loadError.value =
      err instanceof ApiError ? err.message : "加载文档列表失败，请稍后重试";
  } finally {
    loading.value = false;
  }
}

function loadMore() {
  if (!hasMore.value) return;
  page.value += 1;
  void load();
}

onMounted(() => void load(true));

// ===== 上传后自动轮询状态 =====
// 上传是异步的：接口先落 pending 立即返回，真正的切分/向量化在 Celery worker 里跑。
// 这里每 2 秒轮询一次 GET /documents/{id}，直到 ready（成功）或 failed（失败）再提示并刷新。
const POLL_INTERVAL_MS = 2000; // 轮询间隔
const POLL_TIMEOUT_MS = 120_000; // 最多等 2 分钟（embedding + 重试可能较慢）

const pollTimers = new Set<number>();
function clearPolling() {
  for (const t of pollTimers) window.clearTimeout(t);
  pollTimers.clear();
}
onUnmounted(clearPolling);

async function waitForTerminalStatus(id: string): Promise<DocumentOut | null> {
  const deadline = Date.now() + POLL_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const doc = await getDocument(id);
    if (doc.status === "ready" || doc.status === "failed") return doc;
    await new Promise<void>((resolve) => {
      pollTimers.add(window.setTimeout(resolve, POLL_INTERVAL_MS));
    });
  }
  return null; // 超时
}

// ===== 文件校验 =====
const MAX_SIZE_MB = 20;
const ACCEPT_TYPES = [
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "text/plain",
];

// ===== 上传表单 =====
const uploadOpen = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
const pickedFiles = ref<File[]>([]);
const pickedError = ref("");
const topic = ref("");
const effectiveDate = ref("");
const submitting = ref(false);

function openUpload() {
  uploadOpen.value = true;
  void nextTick(() => fileInput.value?.focus());
}

function closeUpload() {
  uploadOpen.value = false;
  pickedFiles.value = [];
  pickedError.value = "";
  topic.value = "";
  effectiveDate.value = "";
  submitting.value = false;
}

function onPickFile() {
  fileInput.value?.click();
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement;
  pickedError.value = "";
  const files = Array.from(input.files ?? []);
  if (files.length === 0) {
    pickedFiles.value = [];
    return;
  }
  const badType = files.find((f) => !ACCEPT_TYPES.includes(f.type));
  if (badType) {
    pickedFiles.value = [];
    pickedError.value = "仅支持 PDF、DOCX、TXT 格式";
    input.value = "";
    return;
  }
  const oversized = files.find((f) => f.size > MAX_SIZE_MB * 1024 * 1024);
  if (oversized) {
    pickedFiles.value = [];
    pickedError.value = `文件大小不能超过 ${MAX_SIZE_MB}MB`;
    input.value = "";
    return;
  }
  pickedFiles.value = files;
}

async function onSubmitUpload() {
  if (submitting.value) return;
  if (pickedFiles.value.length === 0) {
    pickedError.value = "请先选择要上传的文件";
    return;
  }
  submitting.value = true;
  pickedError.value = "";
  try {
    const result = await uploadDocumentsBatch(pickedFiles.value, {
      topic: topic.value.trim() || undefined,
      effectiveDate: effectiveDate.value || undefined,
    });
    closeUpload();
    void load(true);

    const failedItems = result.results.filter((r) => r.status !== "success");
    if (result.succeeded === 0) {
      toast.error("所有文件均未上传成功，请检查文件类型或是否重复");
    } else if (failedItems.length === 0) {
      toast.success(`已上传 ${result.succeeded} 份文档，正在后台处理…`);
    } else {
      toast.success(
        `成功 ${result.succeeded} 份，失败 ${result.failed} 份：` +
          failedItems.map((r) => `${r.filename}（${r.error ?? r.status}）`).join("；"),
      );
    }
    // 成功入队的文档静默轮询到 ready/failed，只刷新列表，不逐个弹 toast（避免刷屏）
    for (const r of result.results) {
      if (r.status === "success" && r.document) {
        void waitForTerminalStatus(r.document.id).finally(() => void load(true));
      }
    }
  } catch (err) {
    pickedError.value =
      err instanceof ApiError ? err.message : "上传失败，请稍后重试";
  } finally {
    submitting.value = false;
  }
}

// ===== 删除 =====
const deletingId = ref<string | null>(null);
const confirmTarget = ref<DocumentOut | null>(null);

function askDelete(doc: DocumentOut) {
  confirmTarget.value = doc;
}

async function onConfirmDelete() {
  const target = confirmTarget.value;
  if (!target || deletingId.value) return;
  deletingId.value = target.id;
  try {
    await deleteDocument(target.id);
    toast.success(`已删除「${target.filename}」`);
    confirmTarget.value = null;
    void load(true);
  } catch (err) {
    toast.error(err instanceof ApiError ? err.message : "删除失败，请稍后重试");
  } finally {
    deletingId.value = null;
  }
}

// ===== 物理清除已删除文档 =====
const purgeOpen = ref(false);
const purging = ref(false);
const purgeConfirmText = ref("");
const canConfirmPurge = computed(() => purgeConfirmText.value.trim() === "清除");

function closePurge() {
  if (purging.value) return;
  purgeOpen.value = false;
  purgeConfirmText.value = "";
}

async function onConfirmPurge() {
  if (!auth.canDelete || purging.value || !canConfirmPurge.value) return;
  purging.value = true;
  try {
    const { deleted_count } = await purgeDeletedDocuments();
    toast.success(deleted_count ? `已彻底清除 ${deleted_count} 份已删除文档` : "没有需要清除的已删除文档");
    purgeOpen.value = false;
    purgeConfirmText.value = "";
    void load(true);
  } catch (err) {
    toast.error(err instanceof ApiError ? err.message : "清除失败，请稍后重试");
  } finally {
    purging.value = false;
  }
}

// ===== 展示辅助 =====
function formatSize(contentType: string): string {
  const map: Record<string, string> = {
    "application/pdf": "PDF",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "DOCX",
    "text/plain": "TXT",
  };
  return map[contentType] ?? contentType;
}

function formatDate(value: string): string {
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}
</script>

<template>
  <section aria-labelledby="doc-title">
    <div class="page-head">
      <div>
        <h1 id="doc-title" class="page-title">文档管理</h1>
        <p class="page-sub">共 {{ documents.length }} 份政策文档{{ hasMore ? "+" : "" }}</p>
      </div>
      <div class="page-actions">
        <button
          v-if="auth.canDelete"
          class="btn btn-ghost purge-trigger"
          type="button"
          @click="purgeOpen = true"
        >
          清除已删除文档
        </button>
        <button
          v-if="auth.canUpload"
          class="btn btn-primary"
          type="button"
          @click="openUpload"
        >
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 5v14M5 12h14" />
          </svg>
          上传文档
        </button>
      </div>
    </div>

    <!-- 加载错误 -->
    <div v-if="loadError" class="card notice notice-error" role="alert">
      <p>{{ loadError }}</p>
      <button class="btn btn-ghost" type="button" @click="load(true)">重试</button>
    </div>

    <!-- 空状态 -->
    <div v-else-if="!loading && documents.length === 0" class="card empty">
      <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor"
        stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <path d="M14 2v6h6" />
      </svg>
      <h2>还没有文档</h2>
      <p v-if="auth.canUpload">点击右上角「上传文档」添加第一份政策文件</p>
      <p v-else>请等待管理员上传政策文件</p>
    </div>

    <!-- 文档表格 -->
    <div v-else class="card table-wrap">
      <table class="doc-table">
        <thead>
          <tr>
            <th scope="col">文件名</th>
            <th scope="col">主题</th>
            <th scope="col">类型</th>
            <th scope="col">状态</th>
            <th scope="col">分块</th>
            <th scope="col">上传时间</th>
            <th v-if="auth.canDelete" scope="col" class="col-action">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="doc in documents" :key="doc.id">
            <td class="cell-name" :title="doc.filename">{{ doc.filename }}</td>
            <td>{{ doc.topic ?? "—" }}</td>
            <td>{{ formatSize(doc.content_type) }}</td>
            <td>
              <StatusBadge :status="doc.status" />
            </td>
            <td class="cell-num">{{ doc.chunk_count }}</td>
            <td class="cell-time">{{ formatDate(doc.created_at) }}</td>
            <td v-if="auth.canDelete" class="col-action">
              <button class="btn btn-danger btn-xs" type="button" @click="askDelete(doc)">
                删除
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 加载更多 -->
    <div v-if="hasMore && !loadError" class="load-more">
      <button class="btn btn-ghost" type="button" :disabled="loading" @click="loadMore">
        {{ loading ? "加载中…" : "加载更多" }}
      </button>
    </div>

    <!-- 上传对话框 -->
    <AppModal :open="uploadOpen" title="上传文档" @close="!submitting && closeUpload()">
      <form class="upload-form" novalidate @submit.prevent="onSubmitUpload">
          <div class="field">
            <span class="field-label">文件（PDF / DOCX / TXT，≤{{ MAX_SIZE_MB }}MB，可多选）</span>
            <button class="file-drop" type="button" @click="onPickFile">
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                <path d="m17 8-5-5-5 5" />
                <path d="M12 3v12" />
              </svg>
              <span v-if="pickedFiles.length">已选 {{ pickedFiles.length }} 个文件</span>
              <span v-else class="file-hint">点击选择文件</span>
            </button>
            <input
              ref="fileInput"
              class="file-hidden"
              type="file"
              accept=".pdf,.docx,.txt"
              multiple
              @change="onFileChange"
            />
            <p v-if="pickedError" class="field-error" role="alert">{{ pickedError }}</p>
          </div>

          <div class="field">
            <label class="field-label" for="upload-topic">主题（可选）</label>
            <input id="upload-topic" v-model="topic" class="field-input" type="text"
              placeholder="如：医疗保障" />
          </div>

          <div class="field">
            <label class="field-label" for="upload-date">生效日期（可选）</label>
            <input id="upload-date" v-model="effectiveDate" class="field-input" type="date" />
          </div>

          <div class="modal-actions">
            <button class="btn btn-ghost" type="button" :disabled="submitting" @click="closeUpload">
              取消
            </button>
            <button class="btn btn-primary" type="submit" :disabled="submitting || !pickedFiles.length">
              <span v-if="submitting" class="spinner" aria-hidden="true"></span>
              {{ submitting ? "上传中…" : "开始上传" }}
            </button>
          </div>
        </form>
    </AppModal>

    <!-- 删除确认 -->
    <AppModal :open="!!confirmTarget" title="确认删除" max-width="400px" @close="confirmTarget = null">
        <p class="del-text">
          确定要删除「<strong>{{ confirmTarget?.filename }}</strong>」吗？删除后不可恢复。
        </p>
        <div class="modal-actions">
          <button class="btn btn-ghost" type="button" :disabled="!!deletingId" @click="confirmTarget = null">
            取消
          </button>
          <button class="btn btn-danger" type="button" :disabled="!!deletingId" @click="onConfirmDelete">
            <span v-if="deletingId" class="spinner" aria-hidden="true"></span>
            {{ deletingId ? "删除中…" : "确认删除" }}
          </button>
        </div>
    </AppModal>

    <!-- 手动清除墓碑行：只对管理员可见，需输入确认词 -->
    <AppModal :open="purgeOpen" title="彻底清除已删除文档" max-width="440px" @close="closePurge">
      <p class="del-text">
        将立即物理清除所有已删除文档在 MySQL 中的记录，并再次清理关联分块、Milvus 向量和文件。
        <strong>不受定时清扫的保留期限制，操作不可撤销；不会影响未删除文档。</strong>
      </p>
      <div class="field purge-field">
        <label class="field-label" for="purge-confirm">请输入「清除」以确认</label>
        <input id="purge-confirm" v-model="purgeConfirmText" class="field-input" type="text"
          autocomplete="off" :disabled="purging" />
      </div>
      <div class="modal-actions">
        <button class="btn btn-ghost" type="button" :disabled="purging" @click="closePurge">取消</button>
        <button class="btn btn-danger" type="button" :disabled="purging || !canConfirmPurge"
          @click="onConfirmPurge">
          <span v-if="purging" class="spinner" aria-hidden="true"></span>
          {{ purging ? "清除中…" : "彻底清除" }}
        </button>
      </div>
    </AppModal>
  </section>
</template>

<style scoped>
.page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 20px;
  flex-wrap: wrap;
}

.page-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.purge-trigger {
  color: var(--danger);
}

.purge-trigger:hover {
  background: var(--surface-muted);
}

.page-title {
  font-size: 1.5rem;
  font-weight: 700;
}

.page-sub {
  color: var(--text-secondary);
  font-size: 0.9375rem;
}

/* 通知条 */
.notice {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 16px 20px;
}

.notice-error {
  border-color: var(--danger);
}

.notice-error p {
  color: var(--danger);
}

/* 空状态 */
.empty {
  padding: 64px 24px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  color: var(--text-muted);
  text-align: center;
}

.empty h2 {
  font-size: 1.125rem;
  color: var(--text-secondary);
}

/* 表格 */
.table-wrap {
  overflow-x: auto;
}

.doc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.9375rem;
}

.doc-table th {
  text-align: left;
  padding: 12px 16px;
  font-size: 0.8125rem;
  font-weight: 600;
  color: var(--text-secondary);
  border-bottom: 1px solid var(--border);
  white-space: nowrap;
}

.doc-table td {
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  vertical-align: middle;
}

.doc-table tbody tr:last-child td {
  border-bottom: none;
}

.doc-table tbody tr {
  transition: background-color 140ms ease-out;
}

.doc-table tbody tr:hover {
  background: var(--surface-muted);
}

.cell-name {
  font-weight: 600;
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cell-num {
  font-variant-numeric: tabular-nums;
}

.cell-time {
  white-space: nowrap;
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}

.col-action {
  text-align: right;
}

.btn-xs {
  min-height: 32px;
  padding: 0 12px;
  font-size: 0.8125rem;
}

/* 加载更多 */
.load-more {
  display: flex;
  justify-content: center;
  margin-top: 20px;
}

/* 模态框内容（容器样式在 AppModal 里） */
.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 20px;
}

.del-text {
  color: var(--text-secondary);
}

.purge-field {
  margin-top: 16px;
}

/* 上传表单 */
.upload-form {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.file-drop {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 52px;
  width: 100%;
  padding: 12px 16px;
  border-radius: var(--radius-sm);
  border: 1.5px dashed var(--border-strong);
  background: var(--surface-muted);
  color: var(--text-secondary);
  text-align: left;
  overflow: hidden;
}

.file-drop:hover {
  border-color: var(--primary);
  color: var(--primary);
}

.file-drop span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-hint {
  color: var(--text-muted);
}

.file-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}

/* Spinner */
.spinner {
  width: 16px;
  height: 16px;
  border-radius: 50%;
  border: 2px solid currentColor;
  border-top-color: transparent;
  animation: spin 0.8s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

/* 小屏适配 */
@media (max-width: 640px) {
  .page-head {
    align-items: stretch;
    flex-direction: column;
  }

  .page-head .btn {
    width: 100%;
  }

  .doc-table th,
  .doc-table td {
    padding: 10px 12px;
  }

  .cell-name {
    max-width: 160px;
  }
}
</style>
