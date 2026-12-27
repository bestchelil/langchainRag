<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import { listSourceChunks, listSources, searchLiteral, searchVector } from "@/api/knowledge-base";
import EmptyState from "@/components/EmptyState.vue";
import type { KnowledgeChunkItem, KnowledgeSearchHit, KnowledgeSourceItem } from "@/types/api";
import { renderMarkdown } from "@/utils/chatMarkdownRenderer";
import { ApiError, getStoredToken } from "@/utils/request";

const props = defineProps<{ kbId: string; initialSourceId?: string }>();

const sources = ref<KnowledgeSourceItem[]>([]);
const selectedSourceId = ref(props.initialSourceId ?? "");
const chunks = ref<KnowledgeChunkItem[]>([]);
const chunkOffset = ref(0);
const loadingChunks = ref(false);

const roleFilter = ref<"all" | "parent" | "child">("all");
const typeFilter = ref<"all" | "text" | "image">("all");
const chunkKeyword = ref("");
const renderMode = ref<"markdown" | "raw">("markdown");
const expandedChunks = ref<Set<string>>(new Set());

const rootRef = ref<HTMLElement | null>(null);
const assetBlobCache = new Map<string, string>();
const assetInflight = new Map<string, Promise<string | null>>();

function prepareChunkMarkdown(raw?: string): string {
  if (!raw) return "";
  const parts = raw.split(/(```[\s\S]*?```)/g);
  return parts
    .map((part, idx) => {
      // 保留围栏代码块原样
      if (idx % 2 === 1) return part;
      // 去除普通文本行前多余缩进，避免 marked 误判为缩进代码块（导致等宽字体）
      const cleanedLines = part
        .replace(/\r\n/g, "\n")
        .split("\n")
        .map((line) => {
          if (/^[ \t]*([-*+]|\d+[.)]|>|\||#)/.test(line)) return line;
          return line.replace(/^[ \t]{2,}/, "");
        });
      // 折叠多余空行，避免 PDF 断行产生大片空白
      return cleanedLines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
    })
    .filter(Boolean)
    .join("\n\n");
}

function formatChunkHtml(content?: string): string {
  return renderMarkdown(prepareChunkMarkdown(content));
}

async function fetchAuthAssetBlob(url: string): Promise<string | null> {
  const cached = assetBlobCache.get(url);
  if (cached) return cached;
  const existing = assetInflight.get(url);
  if (existing) return existing;

  const task = (async () => {
    try {
      const token = getStoredToken();
      const resp = await fetch(url, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!resp.ok) return null;
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      assetBlobCache.set(url, objUrl);
      return objUrl;
    } catch {
      return null;
    } finally {
      assetInflight.delete(url);
    }
  })();

  assetInflight.set(url, task);
  return task;
}

async function hydrateAuthImages() {
  await nextTick();
  const container = rootRef.value;
  if (!container) return;
  const imgs = container.querySelectorAll<HTMLImageElement>("img");
  imgs.forEach((img) => {
    const rawSrc = img.dataset.origSrc || img.getAttribute("src") || "";
    if (!rawSrc.startsWith("/api/knowledge-bases/") || img.dataset.blobLoaded === "1") return;
    if (img.dataset.loadFailed === "1") return;
    img.dataset.origSrc = rawSrc;
    const cached = assetBlobCache.get(rawSrc);
    if (cached) {
      img.src = cached;
      img.dataset.blobLoaded = "1";
      return;
    }
    // 先移除未鉴权 src 防止浏览器触发 401 破图闪烁
    void fetchAuthAssetBlob(rawSrc).then((blobUrl) => {
      if (blobUrl) {
        img.src = blobUrl;
        img.dataset.blobLoaded = "1";
      } else {
        img.dataset.loadFailed = "1";
        img.classList.add("chunk-img-error");
      }
    });
  });
}

function handleMarkdownImageClick(ev: MouseEvent) {
  const target = ev.target as HTMLElement | null;
  if (target?.tagName === "IMG") {
    const src = (target as HTMLImageElement).src;
    if (src && src.startsWith("blob:")) {
      window.open(src, "_blank", "noopener,noreferrer");
    }
  }
}

onBeforeUnmount(() => {
  for (const url of assetBlobCache.values()) {
    URL.revokeObjectURL(url);
  }
  assetBlobCache.clear();
  assetInflight.clear();
});

async function copyChunkContent(content?: string) {
  if (!content) return;
  try {
    await navigator.clipboard.writeText(content);
    MessagePlugin.success("已复制分块内容");
  } catch {
    MessagePlugin.warning("复制失败，请手动选择文本");
  }
}

const activeSearchTab = ref<"hybrid" | "literal">("hybrid");

const literalQuery = ref("");
const literalResults = ref<KnowledgeSearchHit[]>([]);
const literalLoading = ref(false);
const literalSearched = ref(false);

const vectorEnabled = ref(false);
const vectorQuery = ref("");
const vectorMode = ref<"hybrid" | "dense" | "sparse">("hybrid");
const vectorTopK = ref(8);
const vectorExpandParents = ref(true);
const vectorResults = ref<KnowledgeSearchHit[]>([]);
const vectorLoading = ref(false);
const vectorSearched = ref(false);

watch(
  [chunks, vectorResults, renderMode, expandedChunks],
  () => {
    if (renderMode.value === "markdown") {
      void hydrateAuthImages();
    }
  },
  { flush: "post" },
);

function extractLocatorMeta(locators?: unknown[]): {
  heading?: string;
  contextHeader?: string;
  imageUrl?: string;
} {
  if (!Array.isArray(locators)) return {};
  for (const item of locators) {
    if (item && typeof item === "object") {
      const obj = item as Record<string, unknown>;
      return {
        heading: typeof obj.heading === "string" ? obj.heading : undefined,
        contextHeader: typeof obj.context_header === "string" ? obj.context_header : undefined,
        imageUrl: typeof obj.image_url === "string" ? obj.image_url : undefined,
      };
    }
  }
  return {};
}

function formatContextLabel(raw?: string): string {
  if (!raw) return "";
  return raw.trim().replace(/^\[+/, "").replace(/\]+$/, "").trim();
}

function estimateTokens(text: string): number {
  const cjk = (text.match(/[\u4e00-\u9fff]/g) || []).length;
  const words = (text.match(/[A-Za-z0-9_]+/g) || []).length;
  return cjk + words;
}

function detectContentBadges(chunk: KnowledgeChunkItem): string[] {
  const badges: string[] = [];
  const text = chunk.content || "";
  if (chunk.block_type === "image") return ["图片描述"];
  if (/```[\s\S]*?```/.test(text)) badges.push("代码");
  if (/(?:^[ \t]*\|[^\n]*\|[ \t]*(?:\r?\n|$)){2,}/m.test(text)) badges.push("表格");
  if (/\$\$[\s\S]*?\$\$/.test(text)) badges.push("公式");
  if (/!\[[^\]]*\]\([^)]+\)/.test(text)) badges.push("含图");
  return badges;
}

const chunkStats = computed(() => {
  const list = chunks.value;
  if (!list.length) {
    return { total: 0, parents: 0, children: 0, images: 0, totalChars: 0, avgChars: 0, minChars: 0, maxChars: 0 };
  }
  let parents = 0;
  let children = 0;
  let images = 0;
  let totalChars = 0;
  let minChars = Number.POSITIVE_INFINITY;
  let maxChars = 0;
  for (const c of list) {
    if (c.chunk_role === "parent") parents += 1;
    else children += 1;
    if (c.block_type === "image") images += 1;
    const len = (c.content || "").length;
    totalChars += len;
    if (len < minChars) minChars = len;
    if (len > maxChars) maxChars = len;
  }
  return {
    total: list.length,
    parents,
    children,
    images,
    totalChars,
    avgChars: Math.round(totalChars / list.length),
    minChars: Number.isFinite(minChars) ? minChars : 0,
    maxChars,
  };
});

const filteredChunks = computed(() => {
  const kw = chunkKeyword.value.trim().toLowerCase();
  return chunks.value.filter((c) => {
    if (roleFilter.value !== "all" && (c.chunk_role || "child") !== roleFilter.value) return false;
    if (typeFilter.value !== "all" && (c.block_type || "text") !== typeFilter.value) return false;
    if (kw) {
      const meta = extractLocatorMeta(c.locators);
      const hitText = (c.content || "").toLowerCase().includes(kw);
      const hitMeta = (meta.contextHeader || meta.heading || "").toLowerCase().includes(kw);
      if (!hitText && !hitMeta) return false;
    }
    return true;
  });
});

const allExpanded = computed(
  () =>
    filteredChunks.value.length > 0 &&
    filteredChunks.value.every((c) => expandedChunks.value.has(c.id)),
);

function toggleChunk(id: string) {
  const next = new Set(expandedChunks.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  expandedChunks.value = next;
}

function toggleExpandAll() {
  if (allExpanded.value) {
    expandedChunks.value = new Set();
  } else {
    expandedChunks.value = new Set(filteredChunks.value.map((c) => c.id));
  }
}

function jumpToParent(parentId?: string | null) {
  if (!parentId) return;
  const exists = chunks.value.find((c) => c.id === parentId);
  if (!exists) {
    MessagePlugin.info("所属父块不在当前分页内，可切换分页或清空筛选查看");
    return;
  }
  const next = new Set(expandedChunks.value);
  next.add(parentId);
  expandedChunks.value = next;
  const el = document.getElementById(`chunk-card-${parentId}`);
  el?.scrollIntoView({ behavior: "smooth", block: "center" });
}

watch(
  () => props.initialSourceId,
  (val) => {
    if (val) {
      selectedSourceId.value = val;
      void loadChunks(0);
    }
  },
);

async function loadSources() {
  try {
    sources.value = await listSources(props.kbId, 0, 100, false);
    if (!selectedSourceId.value && sources.value.length > 0) {
      selectedSourceId.value = sources.value[0].id;
      await loadChunks(0);
    }
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载来源失败");
  }
}

async function loadChunks(offset = 0) {
  if (!selectedSourceId.value) return;
  loadingChunks.value = true;
  try {
    chunks.value = await listSourceChunks(props.kbId, selectedSourceId.value, offset, 50, true);
    chunkOffset.value = offset;
    expandedChunks.value = new Set();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载分块失败");
  } finally {
    loadingChunks.value = false;
  }
}

async function runLiteral() {
  const q = literalQuery.value.trim();
  if (!q) return;
  literalLoading.value = true;
  literalSearched.value = true;
  try {
    literalResults.value = await searchLiteral(props.kbId, q);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "字面检索失败");
  } finally {
    literalLoading.value = false;
  }
}

async function runVector() {
  const q = vectorQuery.value.trim();
  if (!vectorEnabled.value || !q) return;
  vectorLoading.value = true;
  vectorSearched.value = true;
  try {
    vectorResults.value = await searchVector(
      props.kbId,
      q,
      vectorTopK.value,
      vectorExpandParents.value,
      vectorMode.value,
    );
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "向量检索失败");
  } finally {
    vectorLoading.value = false;
  }
}

function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function highlightParts(text: string, keyword: string): Array<{ text: string; hit: boolean }> {
  const q = keyword.trim();
  if (!q || !text) return [{ text, hit: false }];
  const re = new RegExp(`(${escapeRegExp(q)})`, "gi");
  return text.split(re).filter(Boolean).map((part) => ({
    text: part,
    hit: part.toLowerCase() === q.toLowerCase(),
  }));
}

onMounted(async () => {
  await loadSources();
  if (selectedSourceId.value) void loadChunks(0);
});
</script>

<template>
  <div ref="rootRef" class="chunks-retrieval-grid">
    <!-- 左栏：来源分块浏览器（参考 WeKnora KBChunkingDebug） -->
    <section class="panel-card">
      <div class="panel-head">
        <div class="panel-title-group">
          <h3>来源分块预览</h3>
          <span v-if="chunkStats.total" class="head-count">当前页 {{ chunkStats.total }} 块</span>
        </div>
        <t-select
          v-model="selectedSourceId"
          placeholder="选择来源文档"
          class="source-select"
          @change="loadChunks(0)"
        >
          <t-option v-for="s in sources" :key="s.id" :value="s.id" :label="s.filename" />
        </t-select>
      </div>

      <!-- 画像统计网格（对齐 WeKnora profile-grid） -->
      <div v-if="chunkStats.total" class="profile-grid">
        <div class="profile-cell">
          <div class="cell-value">{{ chunkStats.parents }}</div>
          <div class="cell-label">父块</div>
        </div>
        <div class="profile-cell">
          <div class="cell-value">{{ chunkStats.children }}</div>
          <div class="cell-label">子块</div>
        </div>
        <div class="profile-cell">
          <div class="cell-value">{{ chunkStats.images }}</div>
          <div class="cell-label">图片描述</div>
        </div>
        <div class="profile-cell">
          <div class="cell-value">{{ chunkStats.avgChars }}</div>
          <div class="cell-label">均值字符</div>
        </div>
        <div class="profile-cell">
          <div class="cell-value">{{ chunkStats.minChars }}–{{ chunkStats.maxChars }}</div>
          <div class="cell-label">字符范围</div>
        </div>
      </div>

      <!-- 筛选栏 -->
      <div v-if="chunks.length" class="chunk-toolbar">
        <div class="filter-group">
          <t-select v-model="roleFilter" size="small" class="mini-select">
            <t-option value="all" label="全部角色" />
            <t-option value="parent" label="父块" />
            <t-option value="child" label="子块" />
          </t-select>
          <t-select v-model="typeFilter" size="small" class="mini-select">
            <t-option value="all" label="全部类型" />
            <t-option value="text" label="文本块" />
            <t-option value="image" label="图片块" />
          </t-select>
          <t-input
            v-model="chunkKeyword"
            size="small"
            clearable
            placeholder="过滤当前页内容 / 标题…"
            class="filter-input"
          />
        </div>
        <div class="toolbar-actions">
          <div class="render-mode-switch" role="group" aria-label="内容展示模式">
            <button
              type="button"
              class="mode-btn"
              :class="{ active: renderMode === 'markdown' }"
              @click="renderMode = 'markdown'"
            >
              排版
            </button>
            <button
              type="button"
              class="mode-btn"
              :class="{ active: renderMode === 'raw' }"
              @click="renderMode = 'raw'"
            >
              原文
            </button>
          </div>
          <t-button size="small" variant="text" theme="primary" @click="toggleExpandAll">
            {{ allExpanded ? "全部折叠" : "全部展开" }}
          </t-button>
        </div>
      </div>

      <t-loading :loading="loadingChunks">
        <EmptyState v-if="!selectedSourceId || chunks.length === 0" icon="view-list" title="暂无分块" />
        <EmptyState v-else-if="filteredChunks.length === 0" icon="search" title="没有符合筛选条件的分块" />
        <ol v-else class="chunks-list">
          <li
            v-for="c in filteredChunks"
            :id="`chunk-card-${c.id}`"
            :key="c.id"
            class="chunk-card"
            :class="{
              expanded: expandedChunks.has(c.id),
              'chunk-card--parent': c.chunk_role === 'parent',
              'chunk-card--image': c.block_type === 'image',
            }"
          >
            <button
              type="button"
              class="chunk-meta"
              :aria-expanded="expandedChunks.has(c.id)"
              @click="toggleChunk(c.id)"
            >
              <div class="chunk-meta-main">
                <div class="chunk-meta-top">
                  <span class="chunk-seq">#{{ c.sequence }}</span>
                  <t-tag
                    size="small"
                    :theme="c.chunk_role === 'parent' ? 'primary' : c.block_type === 'image' ? 'warning' : 'default'"
                    variant="light"
                  >
                    {{ c.chunk_role === "parent" ? "父块" : c.block_type === "image" ? "图片" : "子块" }}
                  </t-tag>
                  <span class="chunk-size">{{ (c.content || "").length }} 字</span>
                  <span class="chunk-dot" aria-hidden="true">·</span>
                  <span class="chunk-pos">~{{ estimateTokens(c.content || "") }} tok</span>
                  <template v-if="c.page">
                    <span class="chunk-dot" aria-hidden="true">·</span>
                    <span class="chunk-pos">P{{ c.page }}</span>
                  </template>
                  <span class="chunk-dot" aria-hidden="true">·</span>
                  <span class="chunk-pos">{{ c.start_offset }}–{{ c.end_offset }}</span>
                  <t-tag
                    v-for="badge in detectContentBadges(c)"
                    :key="badge"
                    size="small"
                    variant="outline"
                    class="content-badge"
                  >
                    {{ badge }}
                  </t-tag>
                </div>
                <div
                  v-if="extractLocatorMeta(c.locators).contextHeader"
                  class="chunk-meta-sub"
                  :title="extractLocatorMeta(c.locators).contextHeader"
                >
                  <span class="chunk-ctx-marker" aria-hidden="true">↳</span>
                  <span class="chunk-ctx-text">{{ formatContextLabel(extractLocatorMeta(c.locators).contextHeader) }}</span>
                </div>
              </div>
              <t-icon
                name="chevron-down"
                class="chunk-toggle"
                :class="{ open: expandedChunks.has(c.id) }"
              />
            </button>
            <div class="chunk-body" :class="{ collapsed: !expandedChunks.has(c.id) }">
              <!-- eslint-disable-next-line vue/no-v-html -->
              <div
                v-if="renderMode === 'markdown'"
                class="wk-markdown chunk-markdown"
                @click="handleMarkdownImageClick"
                v-html="formatChunkHtml(c.content)"
              />
              <pre v-else class="chunk-text">{{ c.content }}</pre>
              <div v-if="expandedChunks.has(c.id)" class="chunk-footer">
                <t-button
                  v-if="c.parent_id"
                  size="small"
                  variant="text"
                  theme="primary"
                  @click="jumpToParent(c.parent_id)"
                >
                  定位所属父块
                </t-button>
                <t-button
                  size="small"
                  variant="text"
                  @click="copyChunkContent(c.content)"
                >
                  复制内容
                </t-button>
              </div>
            </div>
          </li>
        </ol>
      </t-loading>

      <div class="pager">
        <t-button size="small" variant="outline" :disabled="chunkOffset === 0" @click="loadChunks(Math.max(0, chunkOffset - 50))">
          上一页
        </t-button>
        <span class="pager-info">
          第 {{ Math.floor(chunkOffset / 50) + 1 }} 页（偏移 {{ chunkOffset }}）
        </span>
        <t-button size="small" variant="outline" :disabled="chunks.length < 50" @click="loadChunks(chunkOffset + 50)">
          下一页
        </t-button>
      </div>
    </section>

    <!-- 右栏：检索调试工作台 -->
    <section class="panel-card search-panel">
      <div class="search-tabs" role="tablist">
        <button
          type="button"
          class="search-tab-btn"
          :class="{ active: activeSearchTab === 'hybrid' }"
          @click="activeSearchTab = 'hybrid'"
        >
          混合 / 语义检索
        </button>
        <button
          type="button"
          class="search-tab-btn"
          :class="{ active: activeSearchTab === 'literal' }"
          @click="activeSearchTab = 'literal'"
        >
          字面子串检索
        </button>
      </div>

      <!-- 标签页 1：混合 / Dense / Sparse 检索 -->
      <div v-show="activeSearchTab === 'hybrid'" class="search-pane">
        <div class="search-options-row">
          <t-checkbox v-model="vectorEnabled">
            允许调用已配置的 Embedding 与重排服务
          </t-checkbox>
          <t-checkbox v-model="vectorExpandParents">展开父块</t-checkbox>
        </div>
        <div class="search-params-row">
          <t-select v-model="vectorMode" size="small" class="vector-mode-select">
            <t-option value="hybrid" label="混合 (RRF)" />
            <t-option value="dense" label="仅向量" />
            <t-option value="sparse" label="仅 BM25" />
          </t-select>
          <t-select v-model="vectorTopK" size="small" class="topk-select">
            <t-option :value="5" label="Top 5" />
            <t-option :value="8" label="Top 8" />
            <t-option :value="15" label="Top 15" />
            <t-option :value="20" label="Top 20" />
          </t-select>
        </div>
        <div class="search-row">
          <t-input
            id="vector-query"
            v-model="vectorQuery"
            clearable
            placeholder="输入语义查询问题…"
            class="search-input-flex"
            @enter="runVector"
          />
          <t-button theme="primary" :disabled="!vectorEnabled" :loading="vectorLoading" @click="runVector">
            检索测试
          </t-button>
        </div>

        <t-loading :loading="vectorLoading">
          <div v-if="vectorResults.length" class="hit-stats-bar">
            <span>共命中 <strong>{{ vectorResults.length }}</strong> 条</span>
            <span class="stats-sep">·</span>
            <span>模式：{{ vectorMode === "hybrid" ? "混合召回 + 重排" : vectorMode === "dense" ? "仅向量" : "仅 BM25" }}</span>
          </div>
          <div v-if="vectorResults.length" class="hit-list">
            <div v-for="(hit, idx) in vectorResults" :key="hit.chunk_id" class="hit-card">
              <div class="hit-head">
                <div class="hit-title-group">
                  <span class="hit-rank">#{{ idx + 1 }}</span>
                  <strong class="hit-filename">{{ hit.filename }}</strong>
                  <span class="meta-text">chunk #{{ hit.sequence }}</span>
                  <span v-if="hit.page" class="meta-text">P{{ hit.page }}</span>
                </div>
                <div class="score-tags yh-mono">
                  <span v-if="hit.score != null" class="score-chip is-primary">
                    score {{ hit.score.toFixed(4) }}
                  </span>
                  <span v-if="hit.rerank_score != null" class="score-chip">
                    rerank {{ hit.rerank_score.toFixed(3) }}
                  </span>
                  <span v-if="hit.rrf_score != null" class="score-chip">
                    rrf {{ hit.rrf_score.toFixed(4) }}
                  </span>
                  <span v-if="hit.dense_score != null" class="score-chip">
                    vec {{ hit.dense_score.toFixed(3) }}
                  </span>
                  <span v-if="hit.sparse_score != null" class="score-chip">
                    bm25 {{ hit.sparse_score.toFixed(2) }}
                  </span>
                </div>
              </div>
              <div
                v-if="extractLocatorMeta(hit.locators).contextHeader"
                class="hit-context-row"
              >
                <span class="chunk-context-pill">
                  {{ extractLocatorMeta(hit.locators).contextHeader }}
                </span>
              </div>
              <!-- eslint-disable-next-line vue/no-v-html -->
              <div
                v-if="renderMode === 'markdown'"
                class="wk-markdown chunk-markdown hit-markdown"
                @click="handleMarkdownImageClick"
                v-html="formatChunkHtml(hit.content)"
              />
              <pre v-else class="hit-text">{{ hit.content }}</pre>
              <details v-if="hit.parent_content" class="parent-box">
                <summary>
                  展开所属父块上下文（{{ hit.parent_content.length }} 字）
                </summary>
                <!-- eslint-disable-next-line vue/no-v-html -->
                <div
                  v-if="renderMode === 'markdown'"
                  class="wk-markdown chunk-markdown parent-markdown"
                  @click="handleMarkdownImageClick"
                  v-html="formatChunkHtml(hit.parent_content)"
                />
                <pre v-else>{{ hit.parent_content }}</pre>
              </details>
            </div>
          </div>
          <EmptyState
            v-else-if="vectorSearched && !vectorLoading"
            icon="search"
            title="未检索到相关切片"
          />
          <EmptyState
            v-else
            icon="play-circle"
            title="开启授权后输入查询，测试召回效果"
          />
        </t-loading>
      </div>

      <!-- 标签页 2：字面量 SQL 检索 -->
      <div v-show="activeSearchTab === 'literal'" class="search-pane">
        <div class="search-row">
          <t-input
            v-model="literalQuery"
            clearable
            placeholder="输入精确关键词或符号…"
            class="search-input-flex"
            @enter="runLiteral"
          />
          <t-button theme="primary" variant="outline" :loading="literalLoading" @click="runLiteral">
            搜索
          </t-button>
        </div>

        <t-loading :loading="literalLoading">
          <div v-if="literalResults.length" class="hit-stats-bar">
            <span>精确匹配 <strong>{{ literalResults.length }}</strong> 条</span>
          </div>
          <div v-if="literalResults.length" class="hit-list">
            <div v-for="(hit, idx) in literalResults" :key="hit.chunk_id" class="hit-card">
              <div class="hit-head">
                <div class="hit-title-group">
                  <span class="hit-rank">#{{ idx + 1 }}</span>
                  <strong class="hit-filename">{{ hit.filename }}</strong>
                  <span class="meta-text">chunk #{{ hit.sequence }}</span>
                  <span v-if="hit.page" class="meta-text">P{{ hit.page }}</span>
                </div>
              </div>
              <pre class="hit-text"><template v-for="(seg, sIdx) in highlightParts(hit.content, literalQuery)" :key="sIdx"><mark v-if="seg.hit" class="kw-mark">{{ seg.text }}</mark><template v-else>{{ seg.text }}</template></template></pre>
            </div>
          </div>
          <EmptyState
            v-else-if="literalSearched && !literalLoading"
            icon="search"
            title="未找到包含该关键词的切片"
          />
          <EmptyState
            v-else
            icon="file-search"
            title="输入关键词进行数据库子串匹配调试"
          />
        </t-loading>
      </div>
    </section>
  </div>
</template>

<style scoped lang="less">
.chunks-retrieval-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr);
  gap: 16px;
  align-items: start;
}
.panel-card {
  min-width: 0;
  padding: 16px 18px;
  border: 1px solid var(--rh-hairline-strong);
  border-top: 2px solid var(--rh-ink);
  background: var(--rh-card);
  h3 {
    margin: 0;
    font-size: 15px;
    font-weight: 800;
    letter-spacing: -0.02em;
  }
}
.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 12px;
}
.panel-title-group {
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.head-count {
  font-size: 12px;
  color: var(--td-text-color-placeholder);
  font-variant-numeric: tabular-nums;
}
.source-select {
  width: 260px;
  max-width: 100%;
}

/* WeKnora 风格画像统计网格 */
.profile-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 1px;
  margin-bottom: 12px;
  background: var(--rh-hairline);
  border: 1px solid var(--rh-hairline-strong);
  overflow: hidden;
}
.profile-cell {
  padding: 9px 6px;
  text-align: center;
  background: var(--td-bg-color-page);
  min-width: 0;
}
.cell-value {
  font-family: var(--app-font-family-mono);
  font-size: clamp(12px, 0.95vw, 15px);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--rh-ink);
  line-height: 1.25;
  white-space: nowrap;
}
.cell-label {
  margin-top: 2px;
  font-size: 11px;
  color: var(--td-text-color-secondary);
}

.chunk-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.filter-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex: 1;
  min-width: 0;
}
.mini-select {
  width: 96px;
  flex-shrink: 0;
}
.filter-input {
  flex: 1;
  min-width: 150px;
  max-width: 260px;
}
.toolbar-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.render-mode-switch {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  background: var(--td-bg-color-secondarycontainer);
  border: 1px solid var(--td-component-stroke);
}
.mode-btn {
  border: 0;
  background: transparent;
  padding: 3px 9px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;

  &:hover {
    color: var(--td-text-color-primary);
  }
  &.active {
    background: var(--rh-ink);
    color: var(--rh-lime);
    font-weight: 700;
  }
}
:root[theme-mode="dark"] .mode-btn.active {
  background: var(--rh-orange);
  color: #111214;
}

/* 扁平发丝线分块列表（去厚左色条与圆角框） */
.chunks-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: 580px;
  overflow-y: auto;
}
.chunk-card {
  flex-shrink: 0;
  border: 1px solid var(--rh-hairline);
  background: var(--rh-card);
  overflow: hidden;
  transition: border-color 140ms var(--ease-settle), box-shadow 140ms var(--ease-settle);

  &:hover {
    border-color: var(--rh-hairline-strong);
  }
  &.expanded {
    border-color: var(--rh-ink);
    box-shadow: var(--td-shadow-1);
  }
  &--parent {
    background: var(--rh-card);
  }
}
:root[theme-mode="dark"] .chunk-card.expanded {
  border-color: var(--rh-orange);
}
.chunk-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  margin: 0;
  padding: 10px 14px;
  background: var(--td-bg-color-secondarycontainer);
  border: none;
  cursor: pointer;
  font-size: 12px;
  color: var(--td-text-color-secondary);
  text-align: left;
  transition: background-color 120ms ease;

  &:hover {
    background: var(--td-bg-color-component-hover);
  }
}
.chunk-meta-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.chunk-meta-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}
.chunk-meta-sub {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  font-family: var(--app-font-family-mono);
  font-size: 11px;
  line-height: 1.35;
  color: var(--rh-ink-soft);
}
.chunk-ctx-marker {
  color: var(--rh-orange-deep);
  font-weight: 700;
  flex-shrink: 0;
}
.chunk-ctx-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chunk-seq {
  flex-shrink: 0;
  font-family: var(--app-font-family-mono);
  font-size: 11.5px;
  font-weight: 700;
  color: var(--rh-ink);
  font-variant-numeric: tabular-nums;
}
.chunk-size {
  flex-shrink: 0;
  font-family: var(--app-font-family-mono);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--rh-ink);
  font-variant-numeric: tabular-nums;
}
.chunk-dot {
  color: var(--rh-faint);
  font-size: 11px;
  user-select: none;
}
.chunk-pos {
  flex-shrink: 0;
  color: var(--rh-mute);
  font-family: var(--app-font-family-mono);
  font-variant-numeric: tabular-nums;
  font-size: 11px;
}
.chunk-context-pill {
  display: inline-block;
  max-width: 100%;
  color: var(--rh-ink-soft);
  font-size: 11px;
  font-family: var(--app-font-family-mono);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.content-badge {
  flex-shrink: 0;
}
.chunk-toggle {
  flex-shrink: 0;
  align-self: center;
  font-size: 16px;
  color: var(--rh-mute);
  transition: transform 160ms var(--ease-settle), color 120ms ease;

  &.open {
    color: var(--rh-ink);
    transform: rotate(180deg);
  }
}
.chunk-body {
  position: relative;
  white-space: normal;
  border-top: 1px solid var(--rh-hairline);
  background: var(--rh-card);
}
.chunk-text {
  margin: 0;
  padding: 14px 16px;
  font-size: 12.5px;
  line-height: 1.68;
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
  color: var(--td-text-color-primary);
  font-family: var(--app-font-family-mono);
}
.chunk-markdown {
  padding: 16px 18px;
  white-space: normal;
  font-family: var(--app-font-family);
  font-size: 13.5px;
  line-height: 1.68;
  color: var(--td-text-color-primary);

  :deep(h1),
  :deep(h2),
  :deep(h3),
  :deep(h4) {
    margin: 0.9em 0 0.4em;
    line-height: 1.4;
    font-weight: 700;
  }
  :deep(h1) { font-size: 1.18em; }
  :deep(h2) { font-size: 1.09em; }
  :deep(h3) { font-size: 1.02em; }
  :deep(p) {
    margin: 0 0 0.55em;
  }
  :deep(p:last-child) {
    margin-bottom: 0;
  }
  :deep(ul),
  :deep(ol) {
    margin: 0.35em 0 0.55em;
    padding-inline-start: 1.45em;
  }
  :deep(code:not(pre code)) {
    font-family: var(--app-font-family-mono);
    font-size: 0.88em;
  }
  :deep(pre) {
    margin: 0.65em 0;
    padding: 10px 12px;
    font-family: var(--app-font-family-mono);
    font-size: 12px;
    line-height: 1.55;
    max-width: 100%;
    overflow-x: auto;
  }
  :deep(table) {
    display: block;
    overflow-x: auto;
    font-size: 12.5px;
    margin: 0.65em 0;
  }
  :deep(th),
  :deep(td) {
    padding: 6px 10px;
    white-space: nowrap;
  }
  :deep(img) {
    display: block;
    max-width: 100%;
    max-height: 240px;
    object-fit: contain;
    margin: 12px 0;
    padding: 6px;
    border: 1px solid var(--rh-hairline);
    background: #fffefa;
    cursor: zoom-in;
  }
  :deep(img.chunk-img-error) {
    padding: 6px 10px;
    font-size: 12px;
    color: var(--td-text-color-placeholder);
    cursor: default;
  }
}
.hit-markdown {
  padding: 2px 0 0;
}
.parent-markdown {
  padding: 8px 0 0;
  font-size: 12.5px;
}
.chunk-body.collapsed {
  max-height: 84px;
  overflow: hidden;

  &::after {
    content: "";
    position: absolute;
    inset: auto 0 0 0;
    height: 30px;
    background: linear-gradient(to bottom, transparent, var(--td-bg-color-container));
    pointer-events: none;
  }
}
.chunk-footer {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  padding: 4px 10px 6px;
  border-top: 1px dashed var(--td-component-stroke);
}

/* 检索面板标签页 */
.search-tabs {
  display: inline-flex;
  align-items: center;
  gap: 16px;
  margin-bottom: 14px;
  border-bottom: 1px solid var(--td-component-stroke);
}
.search-tab-btn {
  border: 0;
  background: transparent;
  padding: 6px 2px 9px;
  font-family: inherit;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
  cursor: pointer;
  transition: color 0.15s ease, box-shadow 0.15s ease;

  &:hover {
    color: var(--td-text-color-primary);
  }
  &.active {
    color: var(--rh-ink);
    font-weight: 800;
    border-bottom: 3px solid var(--rh-orange);
    margin-bottom: -1px;
  }
}
.search-pane {
  display: flex;
  flex-direction: column;
}
.search-options-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}
.search-params-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.search-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: nowrap;
  margin-bottom: 12px;
  :deep(.t-button) {
    flex-shrink: 0;
  }
}
.vector-mode-select {
  width: 112px;
  flex-shrink: 0;
}
.topk-select {
  width: 82px;
  flex-shrink: 0;
}
.search-input-flex {
  flex: 1;
  min-width: 140px;
}
.hit-stats-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  margin-bottom: 10px;
  border-radius: var(--app-radius-sm);
  background: var(--td-bg-color-secondarycontainer);
  font-size: 12px;
  color: var(--td-text-color-secondary);
  font-variant-numeric: tabular-nums;
  .stats-sep {
    color: var(--td-text-color-placeholder);
  }
}
.hit-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 580px;
  overflow-y: auto;
}
.hit-card {
  flex-shrink: 0;
  padding: 12px 14px;
  background: var(--td-bg-color-page);
  border: 1px solid var(--td-component-stroke);
}
.hit-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}
.hit-title-group {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-wrap: wrap;
}
.hit-rank {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 24px;
  height: 20px;
  padding: 0 5px;
  background: var(--rh-ink);
  color: var(--rh-lime);
  font-family: var(--app-font-family-mono);
  font-size: 10px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
:root[theme-mode="dark"] .hit-rank {
  background: var(--rh-orange);
  color: #111214;
}
.hit-filename {
  font-size: 13px;
  font-weight: 700;
  overflow-wrap: anywhere;
}
.hit-context-row {
  margin-bottom: 6px;
}
.score-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.score-chip {
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
  padding: 2px 6px;
  background: var(--rh-card);
  border: 1px solid var(--rh-hairline);
  color: var(--td-text-color-secondary);

  &.is-primary {
    background: var(--rh-accent);
    border-color: var(--rh-accent);
    color: #111214;
    font-weight: 700;
  }
}
.meta-text {
  font-size: 11.5px;
  color: var(--td-text-color-placeholder);
  font-variant-numeric: tabular-nums;
}
.hit-text {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.62;
  color: var(--td-text-color-secondary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  font-family: var(--app-font-family-mono);
}
.kw-mark {
  background: var(--rh-accent);
  color: #111214;
  padding: 0 3px;
  font-weight: 700;
}
.parent-box {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: var(--app-radius-xs);
  background: var(--td-bg-color-secondarycontainer);
  font-size: 12px;
  color: var(--td-text-color-secondary);
  summary {
    cursor: pointer;
    color: var(--td-brand-color);
    font-weight: 500;
  }
  pre {
    margin: 6px 0 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    word-break: break-word;
    font-family: var(--app-font-family-mono, monospace);
    line-height: 1.55;
  }
}
.pager {
  margin-top: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
}
.pager-info {
  font-size: 12px;
  color: var(--td-text-color-placeholder);
  font-variant-numeric: tabular-nums;
}
@media (max-width: 960px) {
  .chunks-retrieval-grid {
    grid-template-columns: 1fr;
  }
}
</style>
