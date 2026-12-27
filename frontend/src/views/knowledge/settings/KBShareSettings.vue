<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import {
  getKnowledgeBaseDetail,
  listKbMembers,
  reindexKnowledgeBase,
  removeKbMember,
  updateKnowledgeBase,
  upsertKbMember,
} from "@/api/knowledge-base";
import { useKbJobsStore } from "@/stores/kbJobs";
import type { KnowledgeBaseDetail, KnowledgeMemberItem } from "@/types/api";
import { ApiError } from "@/utils/request";
import IMChannelsPanel from "@/views/knowledge/settings/IMChannelsPanel.vue";

const props = defineProps<{ kbId: string }>();
const emit = defineEmits<{ updated: [] }>();
const kbJobsStore = useKbJobsStore();
const activeReindexJob = computed(() => kbJobsStore.activeJobByType("vector_reindex"));

const detail = ref<KnowledgeBaseDetail | null>(null);
const members = ref<KnowledgeMemberItem[]>([]);
const name = ref("");
const description = ref("");
const parentChunkSize = ref(1200);
const parentChunkOverlap = ref(0);
const childChunkSize = ref(250);
const childChunkOverlap = ref(50);
const saving = ref(false);
const reindexing = ref(false);

const newUserId = ref("");
const newRole = ref<"owner" | "editor" | "viewer">("viewer");
const addingMember = ref(false);

async function loadAll() {
  try {
    const [d, m] = await Promise.all([getKnowledgeBaseDetail(props.kbId), listKbMembers(props.kbId)]);
    detail.value = d;
    name.value = d.name;
    description.value = d.description ?? "";
    const cc = (d.chunk_config || {}) as Record<string, unknown>;
    parentChunkSize.value = typeof cc.parent_chunk_size === "number" ? cc.parent_chunk_size : 1200;
    parentChunkOverlap.value =
      typeof cc.parent_chunk_overlap === "number" ? cc.parent_chunk_overlap : 0;
    childChunkSize.value = typeof cc.child_chunk_size === "number" ? cc.child_chunk_size : 250;
    childChunkOverlap.value =
      typeof cc.child_chunk_overlap === "number" ? cc.child_chunk_overlap : 50;
    members.value = m;
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载知识库设置失败");
  }
}

async function saveInfo() {
  if (!name.value.trim()) {
    MessagePlugin.warning("名称不能为空");
    return;
  }
  if (childChunkSize.value > parentChunkSize.value) {
    MessagePlugin.warning("子块大小不能大于父块大小");
    return;
  }
  if (parentChunkOverlap.value >= parentChunkSize.value) {
    MessagePlugin.warning("父块重叠必须小于父块大小");
    return;
  }
  if (childChunkOverlap.value >= childChunkSize.value) {
    MessagePlugin.warning("子块重叠必须小于子块大小");
    return;
  }
  saving.value = true;
  try {
    detail.value = await updateKnowledgeBase(props.kbId, {
      name: name.value.trim(),
      description: description.value.trim() || null,
      chunk_config: {
        parent_chunk_size: parentChunkSize.value,
        parent_chunk_overlap: parentChunkOverlap.value,
        child_chunk_size: childChunkSize.value,
        child_chunk_overlap: childChunkOverlap.value,
      },
    });
    MessagePlugin.success("知识库信息已保存");
    emit("updated");
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "保存失败");
  } finally {
    saving.value = false;
  }
}

async function handleReindex() {
  reindexing.value = true;
  try {
    const res = await reindexKnowledgeBase(props.kbId, { asyncProcess: true });
    if (res.job) kbJobsStore.trackJob(res.job);
    else void kbJobsStore.refresh(true);
    if (res.already_running) {
      MessagePlugin.info("已有原子重建向量索引任务正在运行，已接入实时进度");
    } else if (res.status === "queued") {
      MessagePlugin.info("已提交原子重建向量索引任务，可在上方进度条实时查看");
    } else {
      MessagePlugin.success(`索引重建完成：Generation ${res.generation}（共 ${res.indexed_count} 条分块）`);
      await loadAll();
    }
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "重建索引失败");
  } finally {
    reindexing.value = false;
  }
}

async function addMember() {
  if (!newUserId.value.trim()) {
    MessagePlugin.warning("请输入目标用户 ID");
    return;
  }
  addingMember.value = true;
  try {
    await upsertKbMember(props.kbId, { user_id: newUserId.value.trim(), role: newRole.value });
    newUserId.value = "";
    MessagePlugin.success("成员权限已更新");
    members.value = await listKbMembers(props.kbId);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "添加成员失败");
  } finally {
    addingMember.value = false;
  }
}

async function removeMember(userId: string) {
  try {
    await removeKbMember(props.kbId, userId);
    MessagePlugin.success("已移除成员");
    members.value = await listKbMembers(props.kbId);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "移除失败");
  }
}

watch(
  () => kbJobsStore.sourcesCompletedSeq,
  () => {
    void loadAll();
  },
);

onMounted(() => void loadAll());
</script>

<template>
  <div class="kb-settings-grid">
    <section class="panel-card">
      <h3>基本信息与索引状态</h3>
      <t-form label-align="top">
        <t-form-item label="知识库名称">
          <t-input v-model="name" maxlength="200" />
        </t-form-item>
        <t-form-item label="描述">
          <t-textarea v-model="description" :autosize="{ minRows: 3, maxRows: 5 }" />
        </t-form-item>
        <div class="chunk-cfg-grid">
          <t-form-item label="父块上限 (200–8000)">
            <t-input-number v-model="parentChunkSize" :min="200" :max="8000" :step="100" />
          </t-form-item>
          <t-form-item label="父块重叠 (0–2000)">
            <t-input-number v-model="parentChunkOverlap" :min="0" :max="2000" :step="20" />
          </t-form-item>
          <t-form-item label="子块上限 (50–2000)">
            <t-input-number v-model="childChunkSize" :min="50" :max="2000" :step="50" />
          </t-form-item>
          <t-form-item label="子块重叠 (0–500)">
            <t-input-number v-model="childChunkOverlap" :min="0" :max="500" :step="10" />
          </t-form-item>
        </div>
        <div v-if="detail" class="meta-pills">
          <t-tag variant="light">Embedding: {{ detail.embedding_model_id }}</t-tag>
          <t-tag variant="light" theme="primary">Generation: v{{ detail.active_generation }}</t-tag>
          <t-tag variant="light">来源数: {{ detail.source_count ?? 0 }}</t-tag>
        </div>
        <t-space class="mt-14">
          <t-button theme="primary" :loading="saving" @click="saveInfo">保存设置</t-button>
          <t-button
            variant="outline"
            :loading="reindexing"
            :disabled="Boolean(activeReindexJob)"
            @click="handleReindex"
          >
            {{ activeReindexJob ? `重建索引中 ${activeReindexJob.percent}%` : "原子重建向量索引" }}
          </t-button>
        </t-space>
      </t-form>
    </section>

    <section class="panel-card">
      <h3>成员与权限 (RBAC)</h3>
      <div class="member-add-row">
        <t-input v-model="newUserId" placeholder="输入用户 ID (UUID)" class="uid-input" />
        <t-select v-model="newRole" class="role-select">
          <t-option value="viewer" label="Viewer (只读)" />
          <t-option value="editor" label="Editor (读写)" />
          <t-option value="owner" label="Owner (管理)" />
        </t-select>
        <t-button theme="primary" :loading="addingMember" @click="addMember">授权</t-button>
      </div>

      <div class="member-list">
        <div v-for="m in members" :key="m.user_id" class="member-row">
          <div class="member-info">
            <strong>{{ m.username }}</strong>
            <span class="uid-sub">{{ m.user_id }}</span>
          </div>
          <t-space size="small">
            <t-tag size="small" :theme="m.role === 'owner' ? 'primary' : 'default'" variant="light">
              {{ m.role }}
            </t-tag>
            <t-button size="small" variant="text" theme="danger" @click="removeMember(m.user_id)">
              移除
            </t-button>
          </t-space>
        </div>
      </div>
    </section>

    <IMChannelsPanel :kb-id="kbId" />
  </div>
</template>

<style scoped lang="less">
.kb-settings-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.panel-card {
  min-width: 0;
  padding: 18px 20px;
  border: 1px solid var(--rh-hairline-strong);
  border-top: 2px solid var(--rh-ink);
  background: var(--rh-card);
  h3 { margin: 0 0 14px; font-size: 14.5px; font-weight: 800; letter-spacing: -0.015em; }
}
.meta-pills { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.chunk-cfg-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 16px;
  margin-bottom: 12px;
  :deep(.t-form__item) {
    margin-bottom: 0;
  }
  :deep(.t-input-number) {
    width: 100%;
  }
}
.mt-14 { margin-top: 14px; }
.member-add-row { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }
.uid-input { flex: 1; min-width: 160px; }
.role-select { width: 150px; flex-shrink: 0; }
.member-list { display: flex; flex-direction: column; gap: 8px; }
.member-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
}
.member-info {
  min-width: 0;
  flex: 1;
}
.uid-sub {
  display: block;
  font-size: 11px;
  font-family: var(--app-font-family-mono);
  color: var(--td-text-color-placeholder);
  overflow-wrap: anywhere;
}
@media (max-width: 900px) {
  .kb-settings-grid { grid-template-columns: 1fr; }
}
@media (max-width: 520px) {
  .chunk-cfg-grid { grid-template-columns: 1fr; }
}
</style>
