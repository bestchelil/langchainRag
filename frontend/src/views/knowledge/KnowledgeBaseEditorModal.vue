<script setup lang="ts">
import { ref, watch } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import { createKnowledgeBase, getKnowledgeBaseDetail, updateKnowledgeBase } from "@/api/knowledge-base";
import { useKnowledgeStore } from "@/stores/knowledge";
import { useUIStore } from "@/stores/ui";

const emit = defineEmits<{ saved: [id: string] }>();

const uiStore = useUIStore();
const kbStore = useKnowledgeStore();

const name = ref("");
const description = ref("");
const loading = ref(false);
const saving = ref(false);

watch(
  () => [uiStore.showKBEditorModal, uiStore.kbEditorMode, uiStore.kbEditorKbId] as const,
  async ([open, mode, kbId]) => {
    if (!open) return;
    if (mode === "edit" && kbId) {
      loading.value = true;
      try {
        const detail = await getKnowledgeBaseDetail(kbId);
        name.value = detail.name;
        description.value = detail.description ?? "";
      } catch (err) {
        MessagePlugin.error(err instanceof Error ? err.message : "读取知识库信息失败");
      } finally {
        loading.value = false;
      }
    } else {
      name.value = "";
      description.value = "";
    }
  },
);

async function handleSave() {
  const trimmed = name.value.trim();
  if (!trimmed) {
    MessagePlugin.warning("请输入知识库名称");
    return;
  }
  saving.value = true;
  try {
    if (uiStore.kbEditorMode === "edit" && uiStore.kbEditorKbId) {
      const updated = await updateKnowledgeBase(uiStore.kbEditorKbId, {
        name: trimmed,
        description: description.value.trim() || null,
      });
      await kbStore.loadBases(true);
      MessagePlugin.success("知识库已更新");
      uiStore.closeKBEditor();
      emit("saved", updated.id);
    } else {
      const created = await createKnowledgeBase({
        name: trimmed,
        description: description.value.trim() || null,
      });
      await kbStore.loadBases(true);
      MessagePlugin.success("知识库已创建");
      uiStore.closeKBEditor();
      emit("saved", created.id);
    }
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <t-dialog
    :visible="uiStore.showKBEditorModal"
    :header="uiStore.kbEditorMode === 'edit' ? '编辑知识库' : '新建知识库'"
    width="480px"
    :confirm-btn="{ content: '保存', loading: saving, disabled: loading }"
    @confirm="handleSave"
    @close="uiStore.closeKBEditor()"
  >
    <t-loading :loading="loading">
      <t-form layout="vertical">
        <t-form-item label="知识库名称" requiredMark>
          <t-input v-model="name" maxlength="200" placeholder="例如：ESP32-S3 技术文档库" />
        </t-form-item>
        <t-form-item label="描述（可选）">
          <t-textarea
            v-model="description"
            maxlength="2000"
            :autosize="{ minRows: 3, maxRows: 6 }"
            placeholder="说明该知识库包含的文档范围与用途"
          />
        </t-form-item>
      </t-form>
    </t-loading>
  </t-dialog>
</template>
