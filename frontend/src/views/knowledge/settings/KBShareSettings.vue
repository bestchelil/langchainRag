<script setup lang="ts">
import { onMounted, ref } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import {
  getKnowledgeBaseDetail,
  listKbMembers,
  reindexKnowledgeBase,
  removeKbMember,
  updateKnowledgeBase,
  upsertKbMember,
} from "@/api/knowledge-base";
import type { KnowledgeBaseDetail, KnowledgeMemberItem } from "@/types/api";
import { ApiError } from "@/utils/request";
import IMChannelsPanel from "@/views/knowledge/settings/IMChannelsPanel.vue";

const props = defineProps<{ kbId: string }>();
const emit = defineEmits<{ updated: [] }>();

const detail = ref<KnowledgeBaseDetail | null>(null);
const members = ref<KnowledgeMemberItem[]>([]);
const name = ref("");
const description = ref("");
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
  saving.value = true;
  try {
    detail.value = await updateKnowledgeBase(props.kbId, {
      name: name.value.trim(),
      description: description.value.trim() || null,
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
    const res = await reindexKnowledgeBase(props.kbId);
    MessagePlugin.success(`索引重建完成：Generation ${res.generation}（共 ${res.indexed_count} 条分块）`);
    await loadAll();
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

onMounted(() => void loadAll());
</script>

<template>
  <div class="kb-settings-grid">
    <section class="panel-card">
      <h3>基本信息与索引状态</h3>
      <t-form layout="vertical">
        <t-form-item label="知识库名称">
          <t-input v-model="name" maxlength="200" />
        </t-form-item>
        <t-form-item label="描述">
          <t-textarea v-model="description" :autosize="{ minRows: 3, maxRows: 5 }" />
        </t-form-item>
        <div v-if="detail" class="meta-pills">
          <t-tag variant="light">Embedding: {{ detail.embedding_model_id }}</t-tag>
          <t-tag variant="light" theme="primary">Generation: v{{ detail.active_generation }}</t-tag>
          <t-tag variant="light">来源数: {{ detail.source_count ?? 0 }}</t-tag>
        </div>
        <t-space class="mt-14">
          <t-button theme="primary" :loading="saving" @click="saveInfo">保存设置</t-button>
          <t-button variant="outline" :loading="reindexing" @click="handleReindex">原子重建向量索引</t-button>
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
          <div>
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
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
.panel-card {
  padding: 18px 20px;
  border-radius: var(--app-radius-lg);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
  h3 { margin: 0 0 14px; font-size: 15px; font-weight: 600; }
}
.meta-pills { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.mt-14 { margin-top: 14px; }
.member-add-row { display: flex; gap: 8px; margin-bottom: 14px; }
.uid-input { flex: 1; }
.role-select { width: 150px; }
.member-list { display: flex; flex-direction: column; gap: 8px; }
.member-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 12px;
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
}
.uid-sub {
  display: block;
  font-size: 11px;
  font-family: var(--app-font-family-mono);
  color: var(--td-text-color-placeholder);
}
@media (max-width: 900px) {
  .kb-settings-grid { grid-template-columns: 1fr; }
}
</style>
