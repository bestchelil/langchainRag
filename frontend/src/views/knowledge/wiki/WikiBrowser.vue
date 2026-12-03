<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { onBeforeRouteLeave } from "vue-router";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import {
  createWikiFolder,
  createWikiPage,
  deleteWikiFolder,
  deleteWikiPage,
  getWikiPageById,
  getWikiPageBySlug,
  ingestWikiTwoPass,
  lintWiki,
  listWikiDiagnostics,
  listWikiFolders,
  listWikiPages,
  moveWikiPage,
  publishWikiPage,
  repairWikiLinks,
  updateWikiPage,
} from "@/api/wiki";
import EmptyState from "@/components/EmptyState.vue";
import StatusBadge from "@/components/StatusBadge.vue";
import { useAuthStore } from "@/stores/auth";
import type {
  WikiDiagnosticItem,
  WikiFolderItem,
  WikiLintHealth,
  WikiPageDetail,
  WikiPageSummary,
} from "@/types/api";
import { renderMarkdown } from "@/utils/chatMarkdownRenderer";
import { ApiError } from "@/utils/request";
import WikiRevisionDrawer from "@/views/knowledge/wiki/WikiRevisionDrawer.vue";

const props = defineProps<{ kbId: string }>();

const authStore = useAuthStore();
const pages = ref<WikiPageSummary[]>([]);
const folders = ref<WikiFolderItem[]>([]);
const activeFolderId = ref<string>("");
const activeType = ref<string>("");
const searchKeyword = ref("");
const loading = ref(false);

const currentPage = ref<WikiPageDetail | null>(null);
const loadingDetail = ref(false);
const editing = ref(false);
const editTitle = ref("");
const editSummary = ref("");
const editContent = ref("");
const saving = ref(false);
const saveConflict = ref("");

const dirty = computed(
  () =>
    editing.value &&
    !!currentPage.value &&
    (editTitle.value !== currentPage.value.title ||
      editSummary.value !== (currentPage.value.summary || "") ||
      editContent.value !== currentPage.value.content),
);

defineExpose({ dirty, saving });

// 弹窗与抽屉状态
const revDrawerVisible = ref(false);
const createPageOpen = ref(false);
const newPage = ref({ title: "", page_type: "concept", summary: "", content: "" });
const creatingPage = ref(false);

const folderOpen = ref(false);
const folderPathText = ref("");

const ingestOpen = ref(false);
const ingestGranularity = ref<"focused" | "standard" | "exhaustive">("standard");
const ingesting = ref(false);

const lintDrawerOpen = ref(false);
const lintHealth = ref<WikiLintHealth | null>(null);
const linting = ref(false);

const diagDrawerOpen = ref(false);
const diagnostics = ref<WikiDiagnosticItem[]>([]);
const loadingDiag = ref(false);

const pageTypes = [
  { label: "全部", value: "" },
  { label: "概览", value: "summary" },
  { label: "实体", value: "entity" },
  { label: "概念", value: "concept" },
  { label: "目录", value: "index" },
];

async function loadDirectory() {
  loading.value = true;
  try {
    const [pageList, folderList] = await Promise.all([
      listWikiPages(props.kbId, {
        page_type: activeType.value || undefined,
        folder_id: activeFolderId.value || undefined,
        q: searchKeyword.value.trim() || undefined,
        limit: 200,
      }),
      listWikiFolders(props.kbId),
    ]);
    pages.value = pageList;
    folders.value = folderList;
    if (!currentPage.value && pageList.length > 0) {
      await openPage(pageList[0].id, true);
    }
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载 Wiki 列表失败");
  } finally {
    loading.value = false;
  }
}

function canDiscard() {
  return !dirty.value || window.confirm("存在未保存的 Wiki 修改，确定放弃吗？");
}

async function openPage(pageId: string, force = false) {
  if (!force && !canDiscard()) return;
  loadingDetail.value = true;
  saveConflict.value = "";
  try {
    const detail = await getWikiPageById(props.kbId, pageId);
    currentPage.value = detail;
    editTitle.value = detail.title;
    editSummary.value = detail.summary || "";
    editContent.value = detail.content;
    editing.value = false;
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载页面失败");
  } finally {
    loadingDetail.value = false;
  }
}

async function openBySlug(slug: string) {
  if (!canDiscard()) return;
  loadingDetail.value = true;
  try {
    const detail = await getWikiPageBySlug(props.kbId, slug);
    currentPage.value = detail;
    editTitle.value = detail.title;
    editSummary.value = detail.summary || "";
    editContent.value = detail.content;
    editing.value = false;
  } catch (err) {
    MessagePlugin.warning(err instanceof ApiError ? err.message : `未找到页面 ${slug}`);
  } finally {
    loadingDetail.value = false;
  }
}

async function saveEdit() {
  const cur = currentPage.value;
  if (!cur || saving.value) return;
  if (!editTitle.value.trim() || !editContent.value.trim()) {
    MessagePlugin.warning("标题和内容不能为空");
    return;
  }
  saving.value = true;
  saveConflict.value = "";
  try {
    const updated = await updateWikiPage(props.kbId, cur.id, {
      expected_version: cur.version,
      title: editTitle.value.trim(),
      summary: editSummary.value.trim(),
      content: editContent.value,
    });
    currentPage.value = updated;
    editTitle.value = updated.title;
    editSummary.value = updated.summary || "";
    editContent.value = updated.content;
    editing.value = false;
    MessagePlugin.success(`已保存（v${updated.version}）`);
    await loadDirectory();
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      saveConflict.value = "版本冲突（409）：页面已被其他操作更新。请复制修改内容后重新加载。";
    } else {
      MessagePlugin.error(err instanceof ApiError ? err.message : "保存失败");
    }
  } finally {
    saving.value = false;
  }
}

async function handlePublish() {
  const cur = currentPage.value;
  if (!cur) return;
  try {
    const updated = await publishWikiPage(props.kbId, cur.id, cur.version);
    currentPage.value = updated;
    MessagePlugin.success(`已发布 v${updated.published_version ?? updated.version}`);
    await loadDirectory();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "发布失败");
  }
}

function handleDeletePage() {
  const cur = currentPage.value;
  if (!cur) return;
  const dlg = DialogPlugin.confirm({
    header: "删除 Wiki 页面",
    body: `确定删除「${cur.title}」吗？`,
    theme: "danger",
    onConfirm: async () => {
      try {
        await deleteWikiPage(props.kbId, cur.id);
        MessagePlugin.success("页面已删除");
        currentPage.value = null;
        editing.value = false;
        dlg.destroy();
        await loadDirectory();
      } catch (err) {
        MessagePlugin.error(err instanceof ApiError ? err.message : "删除失败");
      }
    },
  });
}

async function handleCreatePage() {
  if (!newPage.value.title.trim() || !newPage.value.content.trim()) {
    MessagePlugin.warning("请填写标题和正文");
    return;
  }
  creatingPage.value = true;
  try {
    const created = await createWikiPage(props.kbId, {
      title: newPage.value.title.trim(),
      page_type: newPage.value.page_type,
      summary: newPage.value.summary.trim(),
      content: newPage.value.content,
      folder_id: activeFolderId.value || null,
    });
    createPageOpen.value = false;
    newPage.value = { title: "", page_type: "concept", summary: "", content: "" };
    MessagePlugin.success("Wiki 页面已创建");
    await loadDirectory();
    await openPage(created.id, true);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "创建失败");
  } finally {
    creatingPage.value = false;
  }
}

async function handleCreateFolder() {
  const parts = folderPathText.value
    .split("/")
    .map((s) => s.trim())
    .filter(Boolean);
  if (!parts.length || parts.length > 3) {
    MessagePlugin.warning("请输入 1–3 层目录名，用 / 分隔");
    return;
  }
  try {
    await createWikiFolder(props.kbId, parts);
    folderOpen.value = false;
    folderPathText.value = "";
    MessagePlugin.success("目录已创建");
    await loadDirectory();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "创建目录失败");
  }
}

async function handleDeleteFolder(folderId: string) {
  try {
    await deleteWikiFolder(props.kbId, folderId);
    if (activeFolderId.value === folderId) activeFolderId.value = "";
    MessagePlugin.success("目录已删除");
    await loadDirectory();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "删除目录失败");
  }
}

async function handleMoveFolder(folderId: string) {
  if (!currentPage.value) return;
  try {
    await moveWikiPage(props.kbId, currentPage.value.slug, folderId || null);
    MessagePlugin.success("已移动页面目录");
    await loadDirectory();
    await openPage(currentPage.value.id, true);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "移动失败");
  }
}

async function handleTwoPassIngest() {
  ingesting.value = true;
  try {
    const res = await ingestWikiTwoPass(props.kbId, { granularity: ingestGranularity.value });
    ingestOpen.value = false;
    MessagePlugin.success(
      `构建完成：新建 ${res.created_pages} · 更新 ${res.updated_pages} · 待人工审核 ${res.deferred_pages}`,
    );
    await loadDirectory();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "两阶段构建失败");
  } finally {
    ingesting.value = false;
  }
}

async function openLint() {
  lintDrawerOpen.value = true;
  linting.value = true;
  try {
    lintHealth.value = await lintWiki(props.kbId);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "健康检查失败");
  } finally {
    linting.value = false;
  }
}

async function handleRepairLinks() {
  linting.value = true;
  try {
    const res = await repairWikiLinks(props.kbId);
    lintHealth.value = res.health;
    MessagePlugin.success(`已重新构建 ${res.linkified_pages} 篇页面的双向链接`);
    await loadDirectory();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "修复失败");
  } finally {
    linting.value = false;
  }
}

async function openDiagnostics() {
  diagDrawerOpen.value = true;
  loadingDiag.value = true;
  try {
    diagnostics.value = await listWikiDiagnostics(props.kbId);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载诊断失败");
  } finally {
    loadingDiag.value = false;
  }
}

function warnBeforeUnload(e: BeforeUnloadEvent) {
  if (dirty.value || saving.value) {
    e.preventDefault();
    e.returnValue = "";
  }
}

onBeforeRouteLeave(() => {
  if (saving.value) return false;
  return canDiscard();
});

onMounted(() => {
  window.addEventListener("beforeunload", warnBeforeUnload);
  void loadDirectory();
});
onBeforeUnmount(() => window.removeEventListener("beforeunload", warnBeforeUnload));
</script>

<template>
  <div class="wiki-browser">
    <!-- 顶部工具栏 -->
    <div class="wiki-topbar">
      <div class="wiki-filters">
        <t-input
          v-model="searchKeyword"
          placeholder="搜索 Wiki 标题…"
          clearable
          class="wiki-search"
          @enter="loadDirectory"
          @clear="loadDirectory"
        >
          <template #prefix-icon><t-icon name="search" /></template>
        </t-input>
        <t-radio-group v-model="activeType" variant="default-filled" size="small" @change="loadDirectory">
          <t-radio-button v-for="pt in pageTypes" :key="pt.value" :value="pt.value">
            {{ pt.label }}
          </t-radio-button>
        </t-radio-group>
      </div>
      <t-space size="small">
        <t-button size="small" variant="outline" @click="openLint">健康检查</t-button>
        <t-button v-if="authStore.canDelete" size="small" variant="outline" @click="openDiagnostics">
          证据诊断
        </t-button>
        <t-button size="small" variant="outline" @click="ingestOpen = true">AI 构建 Wiki</t-button>
        <t-button size="small" theme="primary" @click="createPageOpen = true">新建页面</t-button>
      </t-space>
    </div>

    <!-- 主工作区：左目录 + 右阅读/编辑 -->
    <div class="wiki-split">
      <aside class="wiki-sidebar">
        <div class="folder-header">
          <span>目录分类</span>
          <t-button size="small" variant="text" @click="folderOpen = true">+ 目录</t-button>
        </div>
        <div class="folder-pills">
          <button
            type="button"
            class="folder-pill"
            :class="{ active: !activeFolderId }"
            @click="activeFolderId = ''; loadDirectory()"
          >
            全部页面
          </button>
          <div v-for="f in folders" :key="f.id" class="folder-item">
            <button
              type="button"
              class="folder-pill"
              :class="{ active: activeFolderId === f.id }"
              @click="activeFolderId = f.id; loadDirectory()"
            >
              {{ "· ".repeat(Math.max(0, f.depth - 1)) }}{{ f.name }}
            </button>
            <t-button size="small" variant="text" theme="danger" @click="handleDeleteFolder(f.id)">×</t-button>
          </div>
        </div>

        <div class="page-list-header">页面 ({{ pages.length }})</div>
        <t-loading :loading="loading">
          <div v-if="pages.length === 0" class="empty-list">暂无匹配页面</div>
          <div v-else class="page-list">
            <button
              v-for="item in pages"
              :key="item.id"
              type="button"
              class="page-item"
              :class="{ active: currentPage?.id === item.id }"
              @click="openPage(item.id)"
            >
              <div class="page-item-title">{{ item.title }}</div>
              <div class="page-item-meta">
                <span>{{ item.page_type }}</span>
                <StatusBadge :status="item.status" />
                <span>v{{ item.version }}</span>
              </div>
            </button>
          </div>
        </t-loading>
      </aside>

      <section class="wiki-reader">
        <t-loading :loading="loadingDetail">
          <EmptyState
            v-if="!currentPage"
            icon="book"
            title="选择或创建 Wiki 页面"
            description="支持人工编辑保护、[[slug]] 双向链接、乐观锁版本控制与证据溯源"
          />

          <template v-else>
            <div class="reader-head">
              <div>
                <div class="reader-badges">
                  <t-tag size="small" theme="primary" variant="light">{{ currentPage.page_type }}</t-tag>
                  <StatusBadge :status="currentPage.status" />
                  <t-tag v-if="currentPage.human_edited" size="small" theme="warning" variant="outline">
                    人工编辑保护
                  </t-tag>
                  <span class="ver-pill">v{{ currentPage.version }}</span>
                </div>
                <h2 class="reader-title">{{ currentPage.title }}</h2>
                <p v-if="currentPage.summary" class="reader-summary">{{ currentPage.summary }}</p>
              </div>

              <t-space size="small">
                <t-select
                  v-if="folders.length"
                  :value="currentPage.folder_id || ''"
                  size="small"
                  placeholder="移动目录"
                  class="move-select"
                  @change="(v: string) => handleMoveFolder(v)"
                >
                  <t-option value="" label="根目录" />
                  <t-option v-for="f in folders" :key="f.id" :value="f.id" :label="f.name" />
                </t-select>
                <t-button size="small" variant="outline" @click="revDrawerVisible = true">版本历史 / Diff</t-button>
                <t-button v-if="!editing" size="small" variant="outline" @click="editing = true">编辑</t-button>
                <t-button
                  v-if="!editing && currentPage.status !== 'published'"
                  size="small"
                  theme="primary"
                  @click="handlePublish"
                >
                  发布
                </t-button>
                <t-button size="small" variant="text" theme="danger" @click="handleDeletePage">删除</t-button>
              </t-space>
            </div>

            <t-alert v-if="saveConflict" theme="error" :message="saveConflict" class="mb-12" />

            <template v-if="editing">
              <t-form layout="vertical">
                <t-form-item label="标题">
                  <t-input v-model="editTitle" maxlength="512" />
                </t-form-item>
                <t-form-item label="摘要">
                  <t-input v-model="editSummary" maxlength="1000" />
                </t-form-item>
                <t-form-item label="Markdown 正文">
                  <t-textarea v-model="editContent" :autosize="{ minRows: 12, maxRows: 24 }" />
                </t-form-item>
                <t-space>
                  <t-button theme="primary" :loading="saving" @click="saveEdit">保存修改</t-button>
                  <t-button variant="outline" :disabled="saving" @click="canDiscard() && (editing = false)">取消</t-button>
                </t-space>
              </t-form>
            </template>

            <template v-else>
              <div class="wk-markdown reader-body" v-html="renderMarkdown(currentPage.content)" />

              <!-- 双向内链 -->
              <div v-if="currentPage.out_links.length || currentPage.in_links.length" class="links-panel">
                <div v-if="currentPage.out_links.length" class="link-row">
                  <span>引用页面：</span>
                  <t-tag
                    v-for="slug in currentPage.out_links"
                    :key="slug"
                    size="small"
                    variant="light"
                    class="clickable-tag"
                    @click="openBySlug(slug)"
                  >
                    [[{{ slug }}]]
                  </t-tag>
                </div>
                <div v-if="currentPage.in_links.length" class="link-row">
                  <span>反向引用：</span>
                  <t-tag
                    v-for="slug in currentPage.in_links"
                    :key="slug"
                    size="small"
                    variant="outline"
                    class="clickable-tag"
                    @click="openBySlug(slug)"
                  >
                    [[{{ slug }}]]
                  </t-tag>
                </div>
              </div>

              <!-- 证据分块溯源 -->
              <div v-if="currentPage.evidence_chunks?.length" class="evidence-panel">
                <h4>证据溯源分块 ({{ currentPage.evidence_chunks.length }})</h4>
                <div v-for="ev in currentPage.evidence_chunks" :key="ev.chunk_id" class="ev-card">
                  <div class="ev-head">
                    <strong>{{ ev.filename }}</strong>
                    <span v-if="ev.page">第 {{ ev.page }} 页</span>
                  </div>
                  <p>{{ ev.content }}</p>
                </div>
              </div>
            </template>
          </template>
        </t-loading>
      </section>
    </div>

    <!-- 新建页面 -->
    <t-dialog
      v-model:visible="createPageOpen"
      header="新建 Wiki 页面"
      width="560px"
      :confirm-btn="{ content: '创建', loading: creatingPage }"
      @confirm="handleCreatePage"
    >
      <t-form layout="vertical">
        <t-form-item label="标题" requiredMark><t-input v-model="newPage.title" /></t-form-item>
        <t-form-item label="页面类型">
          <t-select v-model="newPage.page_type">
            <t-option value="concept" label="概念 (concept)" />
            <t-option value="entity" label="实体 (entity)" />
            <t-option value="summary" label="概览 (summary)" />
            <t-option value="index" label="目录 (index)" />
          </t-select>
        </t-form-item>
        <t-form-item label="摘要"><t-input v-model="newPage.summary" /></t-form-item>
        <t-form-item label="Markdown 正文" requiredMark>
          <t-textarea v-model="newPage.content" :autosize="{ minRows: 8, maxRows: 16 }" />
        </t-form-item>
      </t-form>
    </t-dialog>

    <!-- 新建目录 -->
    <t-dialog v-model:visible="folderOpen" header="新建 Wiki 目录" width="420px" @confirm="handleCreateFolder">
      <t-input v-model="folderPathText" placeholder="最多 3 级，例如：硬件架构 / 外设接口" />
    </t-dialog>

    <!-- AI 两阶段构建 -->
    <t-dialog
      v-model:visible="ingestOpen"
      header="AI 两阶段自维护 Wiki 构建"
      width="460px"
      :confirm-btn="{ content: '确认费用并开始构建', loading: ingesting }"
      @confirm="handleTwoPassIngest"
    >
      <p class="dialog-note">将扫描知识库分块并调用大模型生成/增量更新 Wiki（已人工编辑的页面将转为待审核版本，不会静默覆盖）。</p>
      <t-form layout="vertical">
        <t-form-item label="抽取粒度">
          <t-radio-group v-model="ingestGranularity" variant="default-filled">
            <t-radio-button value="focused">精简</t-radio-button>
            <t-radio-button value="standard">标准</t-radio-button>
            <t-radio-button value="exhaustive">详尽</t-radio-button>
          </t-radio-group>
        </t-form-item>
      </t-form>
    </t-dialog>

    <!-- 健康检查抽屉 -->
    <t-drawer v-model:visible="lintDrawerOpen" header="Wiki 健康度与断链检查" size="480px">
      <t-loading :loading="linting">
        <template v-if="lintHealth">
          <p>页面总数：<strong>{{ lintHealth.total_pages }}</strong></p>
          <p>断链数：<strong>{{ lintHealth.broken_links?.length ?? 0 }}</strong></p>
          <p>孤立页：<strong>{{ lintHealth.orphan_pages?.length ?? 0 }}</strong></p>
          <t-button theme="primary" variant="outline" :loading="linting" @click="handleRepairLinks">
            自动修复链接并清理空目录
          </t-button>
        </template>
      </t-loading>
    </t-drawer>

    <!-- 管理员证据诊断抽屉 -->
    <t-drawer v-model:visible="diagDrawerOpen" header="Wiki 证据完整性诊断（管理员）" size="480px">
      <t-loading :loading="loadingDiag">
        <p class="dialog-note">仅返回状态和标识符，无效条目的标题与正文会被服务端安全屏蔽。</p>
        <div class="diag-list">
          <div v-for="d in diagnostics" :key="d.id" class="diag-item">
            <t-tag size="small" :theme="d.status === 'valid' ? 'success' : 'danger'" variant="light">
              {{ d.status === "valid" ? "有效" : "无效" }}
            </t-tag>
            <code>{{ d.id }}</code>
          </div>
        </div>
      </t-loading>
    </t-drawer>

    <WikiRevisionDrawer
      v-model:visible="revDrawerVisible"
      :kb-id="kbId"
      :page="currentPage"
      @rolled-back="(updated) => { currentPage = updated; loadDirectory(); }"
    />
  </div>
</template>

<style scoped lang="less">
.wiki-browser { display: flex; flex-direction: column; gap: 14px; }
.wiki-topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.wiki-filters { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.wiki-search { width: 220px; }

.wiki-split {
  display: grid;
  grid-template-columns: 280px minmax(0, 1fr);
  gap: 16px;
  min-height: 540px;
}
.wiki-sidebar {
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-lg);
  background: var(--td-bg-color-container);
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 700px;
  overflow-y: auto;
}
.folder-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
}
.folder-pills { display: flex; flex-direction: column; gap: 4px; }
.folder-item { display: flex; align-items: center; gap: 4px; }
.folder-pill {
  flex: 1;
  text-align: left;
  padding: 6px 10px;
  border: 0;
  border-radius: var(--app-radius-sm);
  background: transparent;
  color: var(--td-text-color-secondary);
  font-size: 12.5px;
  cursor: pointer;
  &.active { background: var(--td-brand-color-light); color: var(--td-brand-color); font-weight: 600; }
}
.page-list-header {
  padding-top: 8px;
  border-top: 1px solid var(--td-component-stroke);
  font-size: 12px;
  font-weight: 600;
  color: var(--td-text-color-placeholder);
}
.page-list { display: flex; flex-direction: column; gap: 6px; }
.page-item {
  width: 100%;
  text-align: left;
  padding: 9px 10px;
  border-radius: var(--app-radius-md);
  border: 1px solid transparent;
  background: var(--td-bg-color-secondarycontainer);
  cursor: pointer;
  &.active { border-color: var(--td-brand-color); background: var(--td-brand-color-light); }
}
.page-item-title { font-size: 13px; font-weight: 600; color: var(--td-text-color-primary); margin-bottom: 4px; }
.page-item-meta { display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--td-text-color-placeholder); }
.empty-list { padding: 20px; text-align: center; font-size: 12.5px; color: var(--td-text-color-placeholder); }

.wiki-reader {
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-lg);
  background: var(--td-bg-color-container);
  padding: 20px 24px;
}
.reader-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--td-component-stroke);
  margin-bottom: 16px;
}
.reader-badges { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
.ver-pill { font-size: 12px; color: var(--td-text-color-placeholder); font-family: var(--app-font-family-mono); }
.reader-title { margin: 0; font-size: 20px; font-weight: 700; }
.reader-summary { margin: 6px 0 0; font-size: 13px; color: var(--td-text-color-secondary); }
.move-select { width: 130px; }
.mb-12 { margin-bottom: 12px; }
.links-panel, .evidence-panel {
  margin-top: 20px;
  padding-top: 14px;
  border-top: 1px solid var(--td-component-stroke);
}
.link-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 6px; font-size: 12.5px; color: var(--td-text-color-secondary); }
.clickable-tag { cursor: pointer; }
.evidence-panel h4 { margin: 0 0 10px; font-size: 13.5px; }
.ev-card {
  padding: 10px 12px;
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  margin-bottom: 8px;
  .ev-head { display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 4px; }
  p { margin: 0; font-size: 12.5px; color: var(--td-text-color-secondary); white-space: pre-wrap; }
}
.dialog-note { margin: 0 0 12px; font-size: 13px; color: var(--td-text-color-secondary); }
.diag-list { display: flex; flex-direction: column; gap: 8px; }
.diag-item { display: flex; align-items: center; gap: 10px; padding: 8px; border-radius: 6px; background: var(--td-bg-color-secondarycontainer); }

@media (max-width: 900px) {
  .wiki-split { grid-template-columns: 1fr; }
}
</style>
