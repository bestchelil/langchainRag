<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import {
  createWikiPage,
  deleteWikiPage,
  fixWikiLint,
  getWikiConfig,
  getWikiGraph,
  getWikiLint,
  getWikiPage,
  getWikiPageBySlug,
  ingestWiki,
  listWikiFolders,
  listWikiPages,
  publishWikiPage,
  updateWikiConfig,
  updateWikiPage,
  type WikiConfigState,
} from "@/api/wiki";
import type {
  WikiFolderItem,
  WikiGraphResponse,
  WikiLintHealth,
  WikiPageDetail,
  WikiPageSummary,
} from "@/types/api";
import { renderMarkdown } from "@/utils/chatMarkdownRenderer";
import { ApiError } from "@/utils/request";
import WikiRevisionDrawer from "@/views/knowledge/wiki/WikiRevisionDrawer.vue";

const props = defineProps<{ kbId: string }>();

const loading = ref(false);
const ingesting = ref(false);
const savingConfig = ref(false);
const config = ref<WikiConfigState>({
  wiki_enabled: false,
  wiki_granularity: "standard",
  wiki_language: "zh-CN",
  wiki_auto_sync: true,
});

const folders = ref<WikiFolderItem[]>([]);
const pages = ref<WikiPageSummary[]>([]);
const selectedFolderId = ref<string | null>(null);
const filterStatus = ref<string>("");
const searchKeyword = ref("");
const activePage = ref<WikiPageDetail | null>(null);
const lintHealth = ref<WikiLintHealth | null>(null);
const wikiGraph = ref<WikiGraphResponse | null>(null);
const showHealthPanel = ref(false);
const revDrawerVisible = ref(false);

const editDialogVisible = ref(false);
const editMode = ref<"create" | "edit">("create");
const savingPage = ref(false);
const pageForm = reactive({
  title: "",
  slug: "",
  page_type: "concept",
  summary: "",
  aliasesText: "",
  content: "",
  status: "draft" as "draft" | "published" | "stale",
});

const filteredPages = computed(() => {
  return pages.value.filter((p) => {
    if (selectedFolderId.value && p.folder_id !== selectedFolderId.value) return false;
    if (filterStatus.value && p.status !== filterStatus.value) return false;
    if (searchKeyword.value.trim()) {
      const q = searchKeyword.value.trim().toLowerCase();
      return (
        p.title.toLowerCase().includes(q) ||
        p.slug.toLowerCase().includes(q) ||
        p.summary.toLowerCase().includes(q)
      );
    }
    return true;
  });
});

const renderedHtml = computed(() => renderMarkdown(activePage.value?.content || ""));

function statusTheme(status: string): "success" | "warning" | "default" {
  if (status === "published") return "success";
  if (status === "stale") return "warning";
  return "default";
}

function statusLabel(status: string): string {
  if (status === "published") return "已发布";
  if (status === "stale") return "待刷新";
  return "草稿";
}

async function loadAll(selectSlug?: string) {
  if (!props.kbId) return;
  loading.value = true;
  try {
    const [cfgRes, folderRes, pageRes] = await Promise.all([
      getWikiConfig(props.kbId),
      listWikiFolders(props.kbId),
      listWikiPages(props.kbId, { limit: 200 }),
    ]);
    config.value = cfgRes;
    folders.value = folderRes.items;
    pages.value = pageRes.items;

    const targetSlug =
      selectSlug ||
      (activePage.value && pages.value.some((p) => p.slug === activePage.value?.slug)
        ? activePage.value.slug
        : pages.value.find((p) => p.slug === "kb-index")?.slug || pages.value[0]?.slug);
    if (targetSlug) {
      await selectPageBySlug(targetSlug);
    } else {
      activePage.value = null;
    }
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载 Auto-Wiki 数据失败");
  } finally {
    loading.value = false;
  }
}

async function selectPage(pageId: string) {
  try {
    activePage.value = await getWikiPage(props.kbId, pageId);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载词条详情失败");
  }
}

async function selectPageBySlug(slug: string) {
  try {
    activePage.value = await getWikiPageBySlug(props.kbId, slug);
  } catch (err) {
    MessagePlugin.warning(err instanceof ApiError ? err.message : `词条 [[${slug}]] 不存在`);
  }
}

function handleMarkdownClick(ev: MouseEvent) {
  const target = ev.target as HTMLElement | null;
  const anchor = target?.closest?.("a[data-wiki-slug]") as HTMLElement | null;
  if (!anchor) return;
  const slug = anchor.getAttribute("data-wiki-slug");
  if (!slug) return;
  ev.preventDefault();
  void selectPageBySlug(slug);
}

async function saveWikiConfig() {
  savingConfig.value = true;
  try {
    config.value = await updateWikiConfig(props.kbId, { ...config.value });
    MessagePlugin.success("Auto-Wiki 配置已更新");
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "保存 Wiki 配置失败");
  } finally {
    savingConfig.value = false;
  }
}

function confirmAndIngest(refreshStaleOnly: boolean) {
  if (!config.value.wiki_enabled) {
    MessagePlugin.warning("请先开启 Auto-Wiki 开关");
    return;
  }
  const dlg = DialogPlugin.confirm({
    header: refreshStaleOnly ? "刷新待更新词条" : "生成 / 重建 Auto-Wiki",
    body: "该操作将基于当前已就绪文档与图谱事实提炼词条（人工精修词条不会被覆盖）。是否确认消耗模型配额执行？",
    confirmBtn: "确认生成",
    onConfirm: async () => {
      dlg.destroy();
      ingesting.value = true;
      try {
        const res = await ingestWiki(props.kbId, {
          confirm_model_costs: true,
          granularity: config.value.wiki_granularity,
          language: config.value.wiki_language,
          refresh_stale_only: refreshStaleOnly,
          async_process: false,
        });
        MessagePlugin.success(
          `Wiki 生成完成：新增 ${res.created_pages || 0} 页，更新 ${res.updated_pages || 0} 页，跳过人工精修 ${res.skipped_human_edited || 0} 页`,
        );
        await loadAll();
      } catch (err) {
        MessagePlugin.error(err instanceof ApiError ? err.message : "Auto-Wiki 生成失败");
      } finally {
        ingesting.value = false;
      }
    },
  });
}

async function loadHealthAndGraph() {
  try {
    const [lintRes, graphRes] = await Promise.all([
      getWikiLint(props.kbId),
      getWikiGraph(props.kbId, { mode: "full", limit: 60 }),
    ]);
    lintHealth.value = lintRes;
    wikiGraph.value = graphRes;
    showHealthPanel.value = true;
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载 Wiki 健康度失败");
  }
}

async function handleFixLint() {
  try {
    const res = await fixWikiLint(props.kbId);
    lintHealth.value = res.health;
    MessagePlugin.success(`已清理 ${res.removed_links} 处无效断链并重算双链`);
    await loadAll(activePage.value?.slug);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "断链修复失败");
  }
}

function openCreateDialog() {
  editMode.value = "create";
  pageForm.title = "";
  pageForm.slug = "";
  pageForm.page_type = "concept";
  pageForm.summary = "";
  pageForm.aliasesText = "";
  pageForm.content = "";
  pageForm.status = "draft";
  editDialogVisible.value = true;
}

function openEditDialog() {
  if (!activePage.value) return;
  editMode.value = "edit";
  pageForm.title = activePage.value.title;
  pageForm.slug = activePage.value.slug;
  pageForm.page_type = activePage.value.page_type;
  pageForm.summary = activePage.value.summary;
  pageForm.aliasesText = (activePage.value.aliases || []).join(", ");
  pageForm.content = activePage.value.content;
  pageForm.status = (activePage.value.status as "draft" | "published" | "stale") || "draft";
  editDialogVisible.value = true;
}

async function handleSavePage() {
  if (!pageForm.title.trim() || !pageForm.content.trim()) {
    MessagePlugin.warning("标题与正文不能为空");
    return;
  }
  const aliases = pageForm.aliasesText
    .split(/[，,]/)
    .map((s) => s.trim())
    .filter(Boolean);

  savingPage.value = true;
  try {
    let saved: WikiPageDetail;
    if (editMode.value === "create") {
      saved = await createWikiPage(props.kbId, {
        title: pageForm.title.trim(),
        slug: pageForm.slug.trim() || undefined,
        page_type: pageForm.page_type,
        summary: pageForm.summary.trim(),
        aliases,
        content: pageForm.content,
        status: pageForm.status === "published" ? "published" : "draft",
      });
    } else if (activePage.value) {
      saved = await updateWikiPage(props.kbId, activePage.value.id, {
        expected_version: activePage.value.version,
        title: pageForm.title.trim(),
        summary: pageForm.summary.trim(),
        aliases,
        content: pageForm.content,
        status: pageForm.status,
      });
    } else {
      return;
    }
    MessagePlugin.success(editMode.value === "create" ? "词条已创建" : "词条已保存并标记为人工精修");
    editDialogVisible.value = false;
    await loadAll(saved.slug);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "保存词条失败");
  } finally {
    savingPage.value = false;
  }
}

async function handlePublishPage() {
  if (!activePage.value) return;
  try {
    const updated = await publishWikiPage(props.kbId, activePage.value.id, activePage.value.version);
    MessagePlugin.success(`已发布 v${updated.version}`);
    await loadAll(updated.slug);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "发布失败");
  }
}

function handleDeletePage() {
  if (!activePage.value) return;
  const target = activePage.value;
  const dlg = DialogPlugin.confirm({
    header: "删除维基词条",
    body: `确认删除词条《${target.title}》？相关页面内链将在随后刷新。`,
    theme: "warning",
    onConfirm: async () => {
      dlg.destroy();
      try {
        await deleteWikiPage(props.kbId, target.id);
        MessagePlugin.success("词条已删除");
        activePage.value = null;
        await loadAll();
      } catch (err) {
        MessagePlugin.error(err instanceof ApiError ? err.message : "删除失败");
      }
    },
  });
}

onMounted(() => void loadAll());
watch(() => props.kbId, () => void loadAll());
</script>

<template>
  <div class="wiki-browser">
    <div class="wiki-toolbar">
      <div class="wiki-config-group">
        <span class="cfg-label">Auto-Wiki：</span>
        <t-switch v-model="config.wiki_enabled" :loading="savingConfig" @change="saveWikiConfig" />
        <t-select
          v-model="config.wiki_granularity"
          size="small"
          style="width: 112px"
          @change="saveWikiConfig"
        >
          <t-option value="concise" label="精简 (5)" />
          <t-option value="standard" label="标准 (12)" />
          <t-option value="deep" label="深度 (24)" />
        </t-select>
        <t-tooltip content="文档入库就绪后自动异步增量刷新 Wiki">
          <span class="cfg-label">自动同步</span>
        </t-tooltip>
        <t-switch v-model="config.wiki_auto_sync" :loading="savingConfig" @change="saveWikiConfig" />
      </div>

      <t-space size="small">
        <t-button size="small" variant="outline" @click="loadHealthAndGraph">健康体检 (Lint)</t-button>
        <t-button size="small" variant="outline" @click="openCreateDialog">新建词条</t-button>
        <t-button
          size="small"
          variant="outline"
          :loading="ingesting"
          @click="confirmAndIngest(true)"
        >
          增量刷新 Stale
        </t-button>
        <t-button
          size="small"
          theme="primary"
          :loading="ingesting"
          @click="confirmAndIngest(false)"
        >
          生成 / 重建 Wiki
        </t-button>
      </t-space>
    </div>

    <t-alert
      v-if="!config.wiki_enabled"
      theme="info"
      message="当前知识库默认关闭 Auto-Wiki（零额外 LLM 消耗）。可打开上方开关并点击“生成 / 重建 Wiki”按需构建结构化维基。"
      style="margin-bottom: 12px"
    />

    <div v-if="showHealthPanel && lintHealth" class="wiki-health-bar">
      <div class="health-metrics">
        <t-tag variant="light">总词条：{{ lintHealth.total_pages }}</t-tag>
        <t-tag :theme="lintHealth.broken_links.length ? 'warning' : 'success'" variant="light">
          断链：{{ lintHealth.broken_links.length }}
        </t-tag>
        <t-tag :theme="lintHealth.orphan_pages.length ? 'warning' : 'success'" variant="light">
          孤儿页：{{ lintHealth.orphan_pages.length }}
        </t-tag>
        <t-tag
          :theme="(lintHealth.stale_evidence?.length || 0) ? 'warning' : 'success'"
          variant="light"
        >
          无证据支撑：{{ lintHealth.stale_evidence?.length || 0 }}
        </t-tag>
        <t-tag v-if="wikiGraph" variant="light">
          双链图谱：{{ wikiGraph.nodes.length }} 节点 / {{ wikiGraph.edges.length }} 边
        </t-tag>
      </div>
      <t-space size="small">
        <t-button
          v-if="lintHealth.broken_links.length"
          size="small"
          theme="warning"
          variant="outline"
          @click="handleFixLint"
        >
          一键清理断链
        </t-button>
        <t-button size="small" variant="text" @click="showHealthPanel = false">收起</t-button>
      </t-space>
    </div>

    <t-loading :loading="loading">
      <div class="wiki-main-grid">
        <aside class="wiki-sidebar">
          <div class="wiki-search-box">
            <t-input
              v-model="searchKeyword"
              size="small"
              clearable
              placeholder="搜索标题 / slug / 摘要..."
            />
            <t-select v-model="filterStatus" size="small" clearable placeholder="全部状态">
              <t-option value="published" label="已发布" />
              <t-option value="draft" label="草稿" />
              <t-option value="stale" label="待刷新" />
            </t-select>
          </div>

          <div v-if="folders.length" class="wiki-folder-filter">
            <button
              type="button"
              class="folder-chip"
              :class="{ active: selectedFolderId === null }"
              @click="selectedFolderId = null"
            >
              全部目录
            </button>
            <button
              v-for="f in folders"
              :key="f.id"
              type="button"
              class="folder-chip"
              :class="{ active: selectedFolderId === f.id }"
              :style="{ paddingLeft: `${8 + (f.depth - 1) * 10}px` }"
              @click="selectedFolderId = f.id"
            >
              {{ f.name }}
            </button>
          </div>

          <div class="wiki-page-list">
            <div
              v-for="p in filteredPages"
              :key="p.id"
              class="wiki-page-item"
              :class="{ active: activePage?.id === p.id }"
              @click="selectPage(p.id)"
            >
              <div class="item-top">
                <span class="item-title">{{ p.title }}</span>
                <t-tag size="small" :theme="statusTheme(p.status)" variant="light">
                  {{ statusLabel(p.status) }}
                </t-tag>
              </div>
              <div class="item-meta">
                <span>{{ p.page_type }}</span>
                <span>v{{ p.version }}</span>
                <span v-if="p.human_edited" class="human-badge">人工精修</span>
              </div>
            </div>
            <div v-if="!filteredPages.length" class="wiki-empty-tip">暂无符合条件的词条</div>
          </div>
        </aside>

        <section class="wiki-reader">
          <template v-if="activePage">
            <t-alert
              v-if="activePage.status === 'stale'"
              theme="warning"
              message="该词条依赖的底层来源文档已更新或删除，请点击上方“增量刷新 Stale”或人工编辑后重新发布。"
              style="margin-bottom: 12px"
            />

            <div class="reader-header">
              <div>
                <h2>{{ activePage.title }}</h2>
                <div class="reader-tags">
                  <t-tag size="small" variant="outline">{{ activePage.slug }}</t-tag>
                  <t-tag size="small" variant="light">{{ activePage.page_type }}</t-tag>
                  <t-tag size="small" :theme="statusTheme(activePage.status)" variant="light">
                    {{ statusLabel(activePage.status) }} · v{{ activePage.version }}
                  </t-tag>
                  <t-tag v-if="activePage.human_edited" size="small" theme="primary" variant="light">
                    人工精修保护
                  </t-tag>
                  <t-tag
                    v-for="cat in activePage.category_path"
                    :key="cat"
                    size="small"
                    variant="outline"
                  >
                    {{ cat }}
                  </t-tag>
                </div>
              </div>

              <t-space size="small">
                <t-button size="small" variant="outline" @click="openEditDialog">编辑</t-button>
                <t-button
                  v-if="activePage.status !== 'published'"
                  size="small"
                  theme="primary"
                  @click="handlePublishPage"
                >
                  发布
                </t-button>
                <t-button size="small" variant="outline" @click="revDrawerVisible = true">
                  历史 / Diff
                </t-button>
                <t-button size="small" theme="danger" variant="text" @click="handleDeletePage">
                  删除
                </t-button>
              </t-space>
            </div>

            <div v-if="activePage.summary" class="reader-summary">{{ activePage.summary }}</div>

            <!-- eslint-disable-next-line vue/no-v-html -->
            <div class="wk-markdown reader-body" @click="handleMarkdownClick" v-html="renderedHtml" />

            <div v-if="activePage.out_links.length || activePage.in_links.length" class="reader-links">
              <div v-if="activePage.out_links.length" class="links-group">
                <span class="links-label">出链 ({{ activePage.out_links.length }})：</span>
                <t-button
                  v-for="target in activePage.out_links"
                  :key="`out-${target}`"
                  size="small"
                  variant="text"
                  @click="selectPageBySlug(target)"
                >
                  [[{{ target }}]]
                </t-button>
              </div>
              <div v-if="activePage.in_links.length" class="links-group">
                <span class="links-label">入链 ({{ activePage.in_links.length }})：</span>
                <t-button
                  v-for="srcSlug in activePage.in_links"
                  :key="`in-${srcSlug}`"
                  size="small"
                  variant="text"
                  @click="selectPageBySlug(srcSlug)"
                >
                  [[{{ srcSlug }}]]
                </t-button>
              </div>
            </div>

            <div class="reader-evidence">
              <div class="evidence-title">
                可核验原文切片出处（{{ activePage.evidence_chunks?.length || 0 }}）
              </div>
              <div
                v-for="ev in activePage.evidence_chunks || []"
                :key="ev.chunk_id"
                class="evidence-card"
              >
                <div class="evidence-head">
                  <span>{{ ev.filename }}</span>
                  <t-tag size="small" variant="outline">p.{{ ev.page || 1 }}</t-tag>
                </div>
                <div class="evidence-text">{{ ev.content }}</div>
              </div>
              <div v-if="!activePage.evidence_chunks?.length" class="wiki-empty-tip">
                该页面暂未关联具体切片证据（如索引总览页或纯人工新建词条）。
              </div>
            </div>
          </template>

          <div v-else class="reader-empty">
            请从左侧选择词条，或开启 Auto-Wiki 后点击“生成 / 重建 Wiki”自动汇总知识库词条。
          </div>
        </section>
      </div>
    </t-loading>

    <t-dialog
      v-model:visible="editDialogVisible"
      :header="editMode === 'create' ? '新建维基词条' : '编辑维基词条（乐观锁保护）'"
      width="760px"
      :confirm-btn="{ content: '保存', loading: savingPage }"
      @confirm="handleSavePage"
    >
      <t-form label-align="top">
        <t-form-item label="标题">
          <t-input v-model="pageForm.title" placeholder="输入词条标题" />
        </t-form-item>
        <div class="edit-row-two">
          <t-form-item v-if="editMode === 'create'" label="Slug（可选）">
            <t-input v-model="pageForm.slug" placeholder="留空自动生成" />
          </t-form-item>
          <t-form-item label="页面类型">
            <t-select v-model="pageForm.page_type" :disabled="editMode === 'edit'">
              <t-option value="concept" label="concept" />
              <t-option value="entity" label="entity" />
              <t-option value="summary" label="summary" />
              <t-option value="synthesis" label="synthesis" />
              <t-option value="comparison" label="comparison" />
              <t-option value="index" label="index" />
            </t-select>
          </t-form-item>
          <t-form-item label="发布状态">
            <t-select v-model="pageForm.status">
              <t-option value="draft" label="草稿" />
              <t-option value="published" label="已发布" />
              <t-option v-if="editMode === 'edit'" value="stale" label="待刷新" />
            </t-select>
          </t-form-item>
        </div>
        <t-form-item label="摘要">
          <t-input v-model="pageForm.summary" placeholder="一句话概括该词条" />
        </t-form-item>
        <t-form-item label="别名（逗号分隔，用于自动内链匹配）">
          <t-input v-model="pageForm.aliasesText" placeholder="例如：RAG 引擎, 检索增强" />
        </t-form-item>
        <t-form-item label="Markdown 正文（支持 [[slug]] 双向内链）">
          <t-textarea v-model="pageForm.content" :autosize="{ minRows: 8, maxRows: 16 }" />
        </t-form-item>
      </t-form>
    </t-dialog>

    <WikiRevisionDrawer
      v-model:visible="revDrawerVisible"
      :kb-id="kbId"
      :page="activePage"
      @rolled-back="(updated) => loadAll(updated.slug)"
    />
  </div>
</template>

<style scoped lang="less">
.wiki-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--td-component-stroke);
  margin-bottom: 12px;
}
.wiki-config-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.cfg-label {
  font-size: 13px;
  color: var(--td-text-color-secondary);
}
.wiki-health-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  margin-bottom: 12px;
  border-radius: var(--app-radius-md);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
}
.health-metrics {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.wiki-main-grid {
  display: grid;
  grid-template-columns: 280px 1fr;
  gap: 16px;
  min-height: 460px;
}
.wiki-sidebar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  border-right: 1px solid var(--td-component-stroke);
  padding-right: 12px;
}
.wiki-search-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.wiki-folder-filter {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 140px;
  overflow-y: auto;
}
.folder-chip {
  text-align: left;
  border: 0;
  background: transparent;
  padding: 5px 8px;
  border-radius: var(--app-radius-xs);
  font-size: 12px;
  color: var(--td-text-color-secondary);
  cursor: pointer;

  &:hover {
    background: var(--td-bg-color-secondarycontainer);
  }
  &.active {
    background: color-mix(in srgb, var(--td-brand-color) 12%, transparent);
    color: var(--td-brand-color);
    font-weight: 600;
  }
}
.wiki-page-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 520px;
  overflow-y: auto;
}
.wiki-page-item {
  padding: 9px 10px;
  border-radius: var(--app-radius-md);
  border: 1px solid var(--td-component-stroke);
  cursor: pointer;

  &:hover {
    border-color: var(--td-brand-color);
  }
  &.active {
    border-color: var(--td-brand-color);
    background: color-mix(in srgb, var(--td-brand-color) 8%, transparent);
  }
}
.item-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
}
.item-title {
  font-size: 13px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.item-meta {
  display: flex;
  gap: 8px;
  margin-top: 4px;
  font-size: 11px;
  color: var(--td-text-color-secondary);
}
.human-badge {
  color: var(--td-brand-color);
  font-weight: 500;
}
.wiki-reader {
  min-width: 0;
}
.reader-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 10px;

  h2 {
    margin: 0 0 6px;
    font-size: 18px;
  }
}
.reader-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.reader-summary {
  padding: 8px 12px;
  margin-bottom: 12px;
  border-left: 3px solid var(--td-brand-color);
  background: var(--td-bg-color-secondarycontainer);
  font-size: 13px;
  color: var(--td-text-color-secondary);
}
.reader-body {
  padding: 4px 0 16px;
}
.reader-links {
  padding: 10px 12px;
  margin-bottom: 14px;
  border-radius: var(--app-radius-md);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.links-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}
.links-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
}
.reader-evidence {
  border-top: 1px solid var(--td-component-stroke);
  padding-top: 12px;
}
.evidence-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 8px;
}
.evidence-card {
  padding: 10px 12px;
  margin-bottom: 8px;
  border-radius: var(--app-radius-md);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
}
.evidence-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  font-weight: 600;
  margin-bottom: 4px;
}
.evidence-text {
  font-size: 12px;
  line-height: 1.55;
  color: var(--td-text-color-secondary);
  white-space: pre-wrap;
}
.reader-empty,
.wiki-empty-tip {
  padding: 28px 12px;
  text-align: center;
  color: var(--td-text-color-placeholder);
  font-size: 13px;
}
.edit-row-two {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
}
@media (max-width: 900px) {
  .wiki-main-grid {
    grid-template-columns: 1fr;
  }
  .wiki-sidebar {
    border-right: 0;
    border-bottom: 1px solid var(--td-component-stroke);
    padding-right: 0;
    padding-bottom: 12px;
  }
}
</style>
