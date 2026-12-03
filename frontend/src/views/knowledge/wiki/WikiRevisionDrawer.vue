<script setup lang="ts">
import { ref, watch } from "vue";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import { diffWikiPage, listWikiRevisions, rollbackWikiPage } from "@/api/wiki";
import EmptyState from "@/components/EmptyState.vue";
import type { WikiPageDetail, WikiRevisionItem } from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{
  visible: boolean;
  kbId: string;
  page: WikiPageDetail | null;
}>();

const emit = defineEmits<{
  "update:visible": [val: boolean];
  rolledBack: [page: WikiPageDetail];
}>();

const revisions = ref<WikiRevisionItem[]>([]);
const loading = ref(false);
const fromVersion = ref<number | undefined>();
const toVersion = ref<number | undefined>();
const diffText = ref("");
const diffLoading = ref(false);

async function loadRevisions() {
  if (!props.page) return;
  loading.value = true;
  diffText.value = "";
  try {
    revisions.value = await listWikiRevisions(props.kbId, props.page.id);
    if (revisions.value.length >= 2) {
      fromVersion.value = revisions.value[revisions.value.length - 1].version;
      toVersion.value = props.page.version;
    } else if (revisions.value.length === 1) {
      fromVersion.value = revisions.value[0].version;
      toVersion.value = props.page.version;
    }
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载历史版本失败");
  } finally {
    loading.value = false;
  }
}

async function computeDiff() {
  if (!props.page || !fromVersion.value || !toVersion.value) return;
  diffLoading.value = true;
  try {
    const res = await diffWikiPage(props.kbId, props.page.id, fromVersion.value, toVersion.value);
    diffText.value = res.diff || "（两个版本内容完全一致）";
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "对比失败");
  } finally {
    diffLoading.value = false;
  }
}

function handleRollback(targetVersion: number) {
  if (!props.page) return;
  const current = props.page;
  const dlg = DialogPlugin.confirm({
    header: "回滚 Wiki 版本",
    body: `确定基于当前版本 v${current.version} 回滚到历史版本 v${targetVersion} 吗？回滚会生成一个新的递增版本号。`,
    confirmBtn: "确认回滚",
    onConfirm: async () => {
      try {
        const updated = await rollbackWikiPage(props.kbId, current.id, {
          expected_version: current.version,
          target_version: targetVersion,
        });
        MessagePlugin.success(`已回滚至 v${targetVersion}（新版本 v${updated.version}）`);
        dlg.destroy();
        emit("rolledBack", updated);
        emit("update:visible", false);
      } catch (err) {
        MessagePlugin.error(err instanceof ApiError ? err.message : "回滚失败");
      }
    },
  });
}

watch(
  () => [props.visible, props.page?.id] as const,
  ([open]) => {
    if (open && props.page) void loadRevisions();
  },
);
</script>

<template>
  <t-drawer
    :visible="visible"
    :header="`版本历史与 Diff · ${page?.title ?? ''}`"
    size="580px"
    @update:visible="(v: boolean) => emit('update:visible', v)"
  >
    <t-loading :loading="loading">
      <EmptyState v-if="revisions.length === 0" icon="history" title="暂无历史修订记录" />
      <template v-else>
        <div class="diff-controls">
          <t-select v-model="fromVersion" placeholder="起始版本" class="ver-select">
            <t-option v-for="r in revisions" :key="r.version" :value="r.version" :label="`v${r.version}`" />
          </t-select>
          <span>→</span>
          <t-select v-model="toVersion" placeholder="目标版本" class="ver-select">
            <t-option v-for="r in revisions" :key="r.version" :value="r.version" :label="`v${r.version}`" />
            <t-option v-if="page" :value="page.version" :label="`当前 v${page.version}`" />
          </t-select>
          <t-button theme="primary" variant="outline" :loading="diffLoading" @click="computeDiff">
            查看 Diff
          </t-button>
        </div>

        <pre v-if="diffText" class="diff-output">{{ diffText }}</pre>

        <div class="rev-list">
          <div v-for="rev in revisions" :key="rev.version" class="rev-item">
            <div>
              <strong>v{{ rev.version }} · {{ rev.title }}</strong>
              <div class="rev-meta">
                <t-tag v-if="rev.edit_source" size="small" variant="light">{{ rev.edit_source }}</t-tag>
                <span v-if="rev.created_at">{{ rev.created_at }}</span>
              </div>
            </div>
            <t-button
              v-if="page && rev.version !== page.version"
              size="small"
              variant="outline"
              @click="handleRollback(rev.version)"
            >
              回滚到此版本
            </t-button>
          </div>
        </div>
      </template>
    </t-loading>
  </t-drawer>
</template>

<style scoped lang="less">
.diff-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
}
.ver-select {
  width: 120px;
}
.diff-output {
  margin: 0 0 16px;
  padding: 12px;
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  border: 1px solid var(--td-component-stroke);
  font-family: var(--app-font-family-mono);
  font-size: 12px;
  line-height: 1.55;
  overflow-x: auto;
  max-height: 260px;
}
.rev-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.rev-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: var(--app-radius-md);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
}
.rev-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--td-text-color-placeholder);
}
</style>
