<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import { diffWikiRevisions, listWikiRevisions, rollbackWikiPage } from "@/api/wiki";
import type { WikiPageDetail, WikiRevisionItem } from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{
  visible: boolean;
  kbId: string;
  page: WikiPageDetail | null;
}>();

const emit = defineEmits<{
  "update:visible": [value: boolean];
  rolledBack: [page: WikiPageDetail];
}>();

const loading = ref(false);
const diffLoading = ref(false);
const rollingBack = ref(false);
const revisions = ref<WikiRevisionItem[]>([]);
const fromVersion = ref<number | undefined>(undefined);
const toVersion = ref<number | undefined>(undefined);
const diffText = ref("");

const drawerVisible = computed({
  get: () => props.visible,
  set: (v: boolean) => emit("update:visible", v),
});

interface DiffLine {
  type: "add" | "del" | "hunk" | "meta" | "ctx";
  text: string;
}

const diffLines = computed<DiffLine[]>(() => {
  if (!diffText.value) return [];
  return diffText.value.split("\n").map((line) => {
    if (line.startsWith("+++") || line.startsWith("---")) return { type: "meta", text: line };
    if (line.startsWith("@@")) return { type: "hunk", text: line };
    if (line.startsWith("+")) return { type: "add", text: line };
    if (line.startsWith("-")) return { type: "del", text: line };
    return { type: "ctx", text: line };
  });
});

function sourceLabel(src?: string): string {
  if (!src) return "未知来源";
  if (src === "human" || src === "manual") return "人工编辑";
  if (src === "ai" || src === "llm" || src === "ingest") return "Auto-Wiki 生成";
  if (src === "rollback") return "版本回滚";
  if (src === "publish") return "发布快照";
  return src;
}

function formatShortTime(iso?: string | null): string {
  if (!iso) return "";
  return iso.slice(0, 16).replace("T", " ");
}

function selectRevision(rev: WikiRevisionItem) {
  if (!props.page) return;
  if (rev.version === props.page.version) {
    toVersion.value = rev.version;
    const prev = revisions.value.find((r) => r.version < rev.version);
    fromVersion.value = prev ? prev.version : rev.version;
  } else {
    fromVersion.value = rev.version;
    toVersion.value = props.page.version;
  }
  void loadDiff();
}

async function loadRevisions() {
  if (!props.kbId || !props.page) return;
  loading.value = true;
  diffText.value = "";
  try {
    const res = await listWikiRevisions(props.kbId, props.page.id);
    revisions.value = res.items;
    if (revisions.value.length >= 2) {
      toVersion.value = revisions.value[0].version;
      fromVersion.value = revisions.value[1].version;
      await loadDiff();
    } else if (revisions.value.length === 1) {
      toVersion.value = revisions.value[0].version;
      fromVersion.value = revisions.value[0].version;
    }
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载历史版本失败");
  } finally {
    loading.value = false;
  }
}

async function loadDiff() {
  if (!props.kbId || !props.page || !fromVersion.value || !toVersion.value) return;
  if (fromVersion.value === toVersion.value) {
    diffText.value = "";
    return;
  }
  diffLoading.value = true;
  try {
    const res = await diffWikiRevisions(
      props.kbId,
      props.page.id,
      fromVersion.value,
      toVersion.value,
    );
    diffText.value = res.diff || "";
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "版本对比失败");
  } finally {
    diffLoading.value = false;
  }
}

async function handleRollback(targetVersion: number) {
  if (!props.kbId || !props.page) return;
  rollingBack.value = true;
  try {
    const updated = await rollbackWikiPage(props.kbId, props.page.id, {
      expected_version: props.page.version,
      target_version: targetVersion,
    });
    MessagePlugin.success(`已回滚至 v${targetVersion}（当前版本 v${updated.version}）`);
    emit("rolledBack", updated);
    drawerVisible.value = false;
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "版本回滚失败");
  } finally {
    rollingBack.value = false;
  }
}

watch(
  () => props.visible,
  (open) => {
    if (open) void loadRevisions();
  },
);
</script>

<template>
  <t-drawer
    v-model:visible="drawerVisible"
    :header="`版本历史 — ${page?.title || ''}`"
    size="800px"
    placement="right"
    :footer="false"
    attach="body"
    class="wiki-revision-drawer"
  >
    <t-loading :loading="loading" class="rev-loading-wrap">
      <div class="rev-layout">
        <!-- 左侧：紧凑版本时间线（参考 WeKnora WikiRevisionDrawer） -->
        <aside class="rev-list">
          <div
            v-for="rev in revisions"
            :key="rev.version"
            class="rev-item"
            :class="{
              'rev-item--active': rev.version === fromVersion || (rev.version === toVersion && fromVersion === toVersion),
            }"
            @click="selectRevision(rev)"
          >
            <div class="rev-item-primary">
              <span class="rev-version">v{{ rev.version }}</span>
              <span v-if="page && rev.version === page.version" class="rev-current-label">当前</span>
              <t-popconfirm
                v-if="page && rev.version !== page.version"
                :content="`确认将词条回滚至 v${rev.version}？`"
                @confirm="handleRollback(rev.version)"
              >
                <t-button
                  size="small"
                  theme="warning"
                  variant="text"
                  class="rev-rollback-btn"
                  :loading="rollingBack"
                  @click.stop
                >
                  回滚
                </t-button>
              </t-popconfirm>
            </div>
            <div class="rev-item-secondary">
              <span>{{ sourceLabel(rev.edit_source) }}</span>
              <span class="rev-time">{{ formatShortTime(rev.created_at) }}</span>
            </div>
            <div v-if="rev.title" class="rev-item-title">{{ rev.title }}</div>
          </div>
          <div v-if="!loading && !revisions.length" class="rev-empty">暂无历史快照</div>
        </aside>

        <!-- 右侧：着色 Diff 详情 -->
        <div class="rev-detail">
          <div class="rev-detail-head">
            <div class="rev-range">
              <template v-if="fromVersion && toVersion">
                v{{ fromVersion }} → v{{ toVersion }}
              </template>
              <template v-else>版本对比</template>
            </div>
            <div class="rev-selectors">
              <t-select v-model="fromVersion" size="small" style="width: 96px" @change="loadDiff">
                <t-option v-for="rev in revisions" :key="`f-${rev.version}`" :value="rev.version" :label="`v${rev.version}`" />
              </t-select>
              <span class="rev-arrow">→</span>
              <t-select v-model="toVersion" size="small" style="width: 96px" @change="loadDiff">
                <t-option v-for="rev in revisions" :key="`t-${rev.version}`" :value="rev.version" :label="`v${rev.version}`" />
              </t-select>
            </div>
          </div>

          <t-loading :loading="diffLoading" class="rev-diff-loading">
            <div v-if="fromVersion && toVersion && fromVersion === toVersion" class="rev-empty-diff">
              请选择两个不同版本查看差异对比。
            </div>
            <div v-else-if="!diffLines.length" class="rev-empty-diff">
              两个版本正文完全一致。
            </div>
            <pre v-else class="rev-diff-body"><span
              v-for="(line, idx) in diffLines"
              :key="idx"
              :class="['rev-diff-line', `rev-diff-line--${line.type}`]"
            >{{ line.text }}
</span></pre>
          </t-loading>
        </div>
      </div>
    </t-loading>
  </t-drawer>
</template>

<style scoped lang="less">
.rev-loading-wrap {
  height: 100%;
  display: block;
}
.rev-layout {
  display: grid;
  grid-template-columns: 256px minmax(0, 1fr);
  height: 100%;
  min-height: 460px;
}
.rev-list {
  min-width: 0;
  border-right: 1px solid var(--td-component-stroke);
  padding: 12px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.rev-item {
  flex-shrink: 0;
  padding: 9px 10px;
  border-radius: var(--app-radius-md);
  border: 1px solid transparent;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;

  &:hover {
    background: var(--td-bg-color-secondarycontainer);
  }
  &--active {
    background: color-mix(in srgb, var(--td-brand-color) 8%, transparent);
    border-color: color-mix(in srgb, var(--td-brand-color) 32%, transparent);
  }
}
.rev-item-primary {
  display: flex;
  align-items: center;
  gap: 8px;
}
.rev-version {
  font-family: var(--app-font-family-mono, monospace);
  font-size: 13.5px;
  font-weight: 600;
  color: var(--td-text-color-primary);
}
.rev-item--active .rev-version {
  color: var(--td-brand-color);
}
.rev-current-label {
  font-size: 10.5px;
  font-weight: 700;
  color: #111214;
  padding: 1px 6px;
  background: var(--rh-accent);
}
.rev-rollback-btn {
  margin-left: auto;
  padding: 0 4px;
}
.rev-item-secondary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 3px;
  font-size: 11px;
  color: var(--td-text-color-placeholder);
}
.rev-time {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.rev-item-title {
  margin-top: 4px;
  font-size: 12px;
  color: var(--td-text-color-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rev-detail {
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: 14px 18px 18px;
  overflow: hidden;
}
.rev-detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding-bottom: 12px;
  margin-bottom: 12px;
  border-bottom: 1px solid var(--td-component-stroke);
}
.rev-range {
  font-family: var(--app-font-family-mono, monospace);
  font-size: 15px;
  font-weight: 600;
  color: var(--td-text-color-primary);
}
.rev-selectors {
  display: flex;
  align-items: center;
  gap: 6px;
}
.rev-arrow {
  color: var(--td-text-color-placeholder);
}
.rev-diff-loading {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
.rev-diff-body {
  margin: 0;
  padding: 10px 0;
  border-radius: var(--app-radius-md);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
  font-family: var(--app-font-family-mono, monospace);
  font-size: 12px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
  overflow: auto;
  max-height: calc(100vh - 180px);
}
.rev-diff-line {
  display: block;
  padding: 0 12px;
}
.rev-diff-line--add {
  background: color-mix(in srgb, var(--td-success-color) 14%, transparent);
  color: var(--td-text-color-primary);
}
.rev-diff-line--del {
  background: color-mix(in srgb, var(--td-error-color) 12%, transparent);
  color: var(--td-text-color-secondary);
}
.rev-diff-line--hunk {
  background: color-mix(in srgb, var(--td-brand-color) 8%, transparent);
  color: var(--td-brand-color);
  font-weight: 500;
}
.rev-diff-line--meta {
  color: var(--td-text-color-placeholder);
  font-weight: 600;
}
.rev-empty,
.rev-empty-diff {
  padding: 28px 12px;
  text-align: center;
  color: var(--td-text-color-placeholder);
  font-size: 13px;
}
@media (max-width: 720px) {
  .rev-layout {
    grid-template-columns: 1fr;
  }
  .rev-list {
    border-right: 0;
    border-bottom: 1px solid var(--td-component-stroke);
    max-height: 220px;
  }
}
</style>
