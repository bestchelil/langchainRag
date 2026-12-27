<script setup lang="ts">
import { MessagePlugin } from "tdesign-vue-next";
import { onMounted, ref } from "vue";

import { createMcpToken, deleteMcpToken, listMcpTokens } from "@/api/mcp";
import { useKnowledgeStore } from "@/stores/knowledge";
import type { McpTokenItem } from "@/types/api";

const kbStore = useKnowledgeStore();

const loading = ref(false);
const creating = ref(false);
const tokens = ref<McpTokenItem[]>([]);

const tokenName = ref("");
const selectedKbIds = ref<string[]>([]);
const newlyCreatedToken = ref<string>("");

async function loadAll() {
  loading.value = true;
  try {
    await kbStore.loadBases();
    tokens.value = await listMcpTokens();
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "加载 MCP Token 失败");
  } finally {
    loading.value = false;
  }
}

async function handleCreate() {
  if (!tokenName.value.trim()) {
    MessagePlugin.warning("请填写 Token 名称");
    return;
  }
  if (!selectedKbIds.value.length) {
    MessagePlugin.warning("请至少选择一个授权知识库");
    return;
  }
  creating.value = true;
  try {
    const res = await createMcpToken({
      name: tokenName.value.trim(),
      knowledge_base_ids: selectedKbIds.value,
    });
    newlyCreatedToken.value = res.token;
    tokenName.value = "";
    selectedKbIds.value = [];
    MessagePlugin.success("MCP 只读 Token 已创建，请立即复制保存");
    tokens.value = await listMcpTokens();
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "创建 MCP Token 失败");
  } finally {
    creating.value = false;
  }
}

async function copyToken(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    MessagePlugin.success("已复制到剪贴板");
  } catch {
    MessagePlugin.warning("复制失败，请手动选中复制");
  }
}

async function handleDelete(id: string) {
  try {
    await deleteMcpToken(id);
    MessagePlugin.success("MCP Token 已吊销");
    tokens.value = await listMcpTokens();
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "吊销失败");
  }
}

onMounted(() => void loadAll());
</script>

<template>
  <div class="mcp-settings">
    <t-alert theme="info" :close="false">
      <template #message>
        MCP Server（<code>POST /api/mcp</code>）仅开放 <code>search_knowledge</code> 与
        <code>query_graph</code> 只读工具，严格受限于绑定知识库与租户边界；Token 明文仅在创建时展示一次。
      </template>
    </t-alert>

    <div v-if="newlyCreatedToken" class="token-reveal">
      <div class="reveal-label">新签发 Token（关闭后将无法再次查看）：</div>
      <div class="reveal-row">
        <code class="reveal-code">{{ newlyCreatedToken }}</code>
        <t-button size="small" theme="primary" @click="copyToken(newlyCreatedToken)">复制</t-button>
      </div>
    </div>

    <div class="create-row">
      <t-input v-model="tokenName" placeholder="Token 名称（如 Cursor 只读接入）" class="name-input" />
      <t-select
        v-model="selectedKbIds"
        multiple
        placeholder="选择授权知识库（可多选）"
        class="kb-select"
      >
        <t-option v-for="b in kbStore.bases" :key="b.id" :value="b.id" :label="b.name" />
      </t-select>
      <t-button theme="primary" :loading="creating" @click="handleCreate">签发 Token</t-button>
    </div>

    <t-loading :loading="loading">
      <div v-if="!tokens.length && !loading" class="empty-tip">暂无 MCP API Token</div>
      <div v-else class="token-list">
        <div v-for="t in tokens" :key="t.id" class="token-row">
          <div>
            <strong>{{ t.name }}</strong>
            <t-tag size="small" variant="light" style="margin-left: 8px">{{ t.token_prefix }}...</t-tag>
            <div class="token-sub">
              授权库数：{{ t.knowledge_base_ids.length }} | 最近使用：{{ t.last_used_at || "未使用" }}
            </div>
          </div>
          <t-button size="small" theme="danger" variant="text" @click="handleDelete(t.id)">
            吊销
          </t-button>
        </div>
      </div>
    </t-loading>
  </div>
</template>

<style scoped lang="less">
.mcp-settings {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.token-reveal {
  padding: 12px 14px;
  border: 1px solid var(--rh-orange);
  border-left: 3px solid var(--rh-orange);
  background: var(--td-warning-color-1);
}
.reveal-label {
  font-size: 12px;
  font-weight: 600;
  margin-bottom: 6px;
}
.reveal-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.reveal-code {
  flex: 1;
  word-break: break-all;
  font-size: 12px;
}
.create-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.name-input {
  width: 220px;
}
.kb-select {
  flex: 1;
  min-width: 220px;
}
.empty-tip {
  padding: 24px;
  text-align: center;
  color: var(--td-text-color-secondary);
}
.token-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.token-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 14px;
  border: 1px solid var(--rh-hairline-strong);
  background: var(--td-bg-color-secondarycontainer);
  > div {
    min-width: 0;
    flex: 1;
  }
}
.token-sub {
  margin-top: 4px;
  font-size: 12px;
  color: var(--td-text-color-secondary);
}
</style>
