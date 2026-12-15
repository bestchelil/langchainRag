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
const rollingBack = ref(false);
const revisions = ref<WikiRevisionItem[]>([]);
const fromVersion = ref<number | undefined>(undefined);
const toVersion = ref<number | undefined>(undefined);
const diffText = ref("");

const dialogVisible = computed({
  get: () => props.visible,
  set: (v: boolean) => emit("update:visible", v),
});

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
  try {
    const res = await diffWikiRevisions(
      props.kbId,
      props.page.id,
      fromVersion.value,
      toVersion.value,
    );
    diffText.value = res.diff || "两个版本正文完全一致。";
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "版本对比失败");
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
    dialogVisible.value = false;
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
  <t-dialog
    v-model:visible="dialogVisible"
    :header="`版本历史与差异对比 — ${page?.title || ''}`"
    width="880px"
    :footer="false"
  >
    <t-loading :loading="loading">
      <div class="rev-layout">
        <div class="rev-list">
          <div class="rev-section-title">历史快照</div>
          <div v-for="rev in revisions" :key="rev.version" class="rev-row">
            <div class="rev-row-meta">
              <t-tag size="small" theme="primary" variant="light">v{{ rev.version }}</t-tag>
              <t-tag size="small" variant="outline">{{ rev.edit_source || "unknown" }}</t-tag>
              <span class="rev-time">{{ rev.created_at ? rev.created_at.slice(0, 19).replace("T", " ") : "" }}</span>
            </div>
            <div class="rev-row-title">{{ rev.title }}</div>
            <div class="rev-row-actions">
              <t-button
                v-if="page && rev.version !== page.version"
                size="small"
                theme="warning"
                variant="text"
                :loading="rollingBack"
                @click="handleRollback(rev.version)"
              >
                回滚至此版本
              </t-button>
              <t-tag v-else size="small" theme="success" variant="light">当前版本</t-tag>
            </div>
          </div>
          <div v-if="!revisions.length" class="rev-empty">暂无历史快照</div>
        </div>

        <div class="rev-diff">
          <div class="rev-diff-toolbar">
            <span>对比版本：</span>
            <t-select v-model="fromVersion" size="small" style="width: 110px" @change="loadDiff">
              <t-option v-for="rev in revisions" :key="`f-${rev.version}`" :value="rev.version" :label="`v${rev.version}`" />
            </t-select>
            <span>→</span>
            <t-select v-model="toVersion" size="small" style="width: 110px" @change="loadDiff">
              <t-option v-for="rev in revisions" :key="`t-${rev.version}`" :value="rev.version" :label="`v${rev.version}`" />
            </t-select>
          </div>
          <pre class="rev-diff-pre">{{ diffText || "选择两个版本查看 Unified Diff" }}</pre>
        </div>
      </div>
    </t-loading>
  </t-dialog>
</template>

<style scoped lang="less">
.rev-layout {
  display: grid;
  grid-template-columns: 280px 1fr;
  gap: 16px;
  min-height: 360px;
}
.rev-list {
  border-right: 1px solid var(--td-component-stroke);
  padding-right: 12px;
  max-height: 460px;
  overflow-y: auto;
}
.rev-section-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 10px;
}
.rev-row {
  padding: 10px;
  margin-bottom: 8px;
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
}
.rev-row-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.rev-time {
  font-size: 11px;
  color: var(--td-text-color-secondary);
}
.rev-row-title {
  font-size: 13px;
  font-weight: 500;
  margin: 6px 0;
}
.rev-row-actions {
  display: flex;
  justify-content: flex-end;
}
.rev-diff {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.rev-diff-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.rev-diff-pre {
  flex: 1;
  margin: 0;
  padding: 12px;
  max-height: 410px;
  overflow: auto;
  border-radius: var(--app-radius-md);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
  font-family: var(--app-font-family-mono);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
}
.rev-empty {
  color: var(--td-text-color-placeholder);
  font-size: 13px;
}
</style>
