<script setup lang="ts">
import { onMounted, ref } from "vue";
import { MessagePlugin } from "tdesign-vue-next";

import { callMcpRpc, testChannelWebhook } from "@/api/integration";
import { useKnowledgeStore } from "@/stores/knowledge";
import { ApiError } from "@/utils/request";

const kbStore = useKnowledgeStore();

const mcpTools = ref<Array<{ name: string; description: string }>>([]);
const mcpLoading = ref(false);
const selectedKbId = ref("");
const mcpToolName = ref<"search_knowledge_base" | "query_wiki">("search_knowledge_base");
const mcpQueryOrSlug = ref("");
const mcpOutput = ref("");

const channelType = ref<"feishu" | "wecom" | "slack">("feishu");
const channelText = ref("");
const channelLoading = ref(false);
const channelOutput = ref("");

async function loadMcpTools() {
  mcpLoading.value = true;
  try {
    const res = await callMcpRpc<{ tools: Array<{ name: string; description: string }> }>("tools/list");
    mcpTools.value = res.result?.tools ?? [];
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载 MCP 工具列表失败");
  } finally {
    mcpLoading.value = false;
  }
}

async function runMcpCall() {
  if (!selectedKbId.value || !mcpQueryOrSlug.value.trim()) {
    MessagePlugin.warning("请选择知识库并输入查询词或 Wiki slug");
    return;
  }
  mcpLoading.value = true;
  try {
    const args =
      mcpToolName.value === "search_knowledge_base"
        ? { knowledge_base_id: selectedKbId.value, query: mcpQueryOrSlug.value.trim(), top_k: 5 }
        : { knowledge_base_id: selectedKbId.value, slug: mcpQueryOrSlug.value.trim() };
    const res = await callMcpRpc("tools/call", { name: mcpToolName.value, arguments: args });
    mcpOutput.value = JSON.stringify(res, null, 2);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "调用 MCP 失败");
  } finally {
    mcpLoading.value = false;
  }
}

async function runChannelTest() {
  if (!selectedKbId.value || !channelText.value.trim()) {
    MessagePlugin.warning("请选择知识库并输入测试消息");
    return;
  }
  channelLoading.value = true;
  try {
    const res = await testChannelWebhook(channelType.value, {
      knowledge_base_id: selectedKbId.value,
      text: channelText.value.trim(),
    });
    channelOutput.value = JSON.stringify(res, null, 2);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "调用 Channel Webhook 失败");
  } finally {
    channelLoading.value = false;
  }
}

onMounted(async () => {
  await kbStore.loadBases();
  if (kbStore.bases.length > 0 && !selectedKbId.value) {
    selectedKbId.value = kbStore.bases[0].id;
  }
  void loadMcpTools();
});
</script>

<template>
  <div class="integration-settings">
    <div class="sec-card">
      <div class="sec-head">
        <div>
          <h3>MCP Server (JSON-RPC 2.0)</h3>
          <p>端点：<code>POST /api/mcp</code>（Bearer Token 鉴权，供 Cursor / Claude Code / Trae 等接入）</p>
        </div>
        <t-button size="small" variant="outline" :loading="mcpLoading" @click="loadMcpTools">刷新工具列表</t-button>
      </div>

      <div v-if="mcpTools.length" class="tools-pills">
        <t-tag v-for="tool in mcpTools" :key="tool.name" variant="light" theme="primary">
          {{ tool.name }}
        </t-tag>
      </div>

      <div class="test-form">
        <t-select v-model="selectedKbId" placeholder="选择测试知识库" class="w-200">
          <t-option v-for="kb in kbStore.bases" :key="kb.id" :value="kb.id" :label="kb.name" />
        </t-select>
        <t-select v-model="mcpToolName" class="w-180">
          <t-option value="search_knowledge_base" label="search_knowledge_base" />
          <t-option value="query_wiki" label="query_wiki" />
        </t-select>
        <t-input
          v-model="mcpQueryOrSlug"
          :placeholder="mcpToolName === 'query_wiki' ? '输入 Wiki slug' : '输入检索关键词'"
          class="flex-1"
        />
        <t-button theme="primary" :loading="mcpLoading" @click="runMcpCall">测试调用</t-button>
      </div>
      <pre v-if="mcpOutput" class="json-out">{{ mcpOutput }}</pre>
    </div>

    <div class="sec-card">
      <h3>IM 机器人渠道 Webhook</h3>
      <p class="sub">
        已开放：<code>/api/channels/feishu/webhook</code> · <code>/api/channels/wecom/webhook</code> · <code>/api/channels/slack/events</code>
      </p>
      <div class="test-form">
        <t-select v-model="channelType" class="w-140">
          <t-option value="feishu" label="飞书" />
          <t-option value="wecom" label="企业微信" />
          <t-option value="slack" label="Slack" />
        </t-select>
        <t-select v-model="selectedKbId" placeholder="目标知识库" class="w-200">
          <t-option v-for="kb in kbStore.bases" :key="kb.id" :value="kb.id" :label="kb.name" />
        </t-select>
        <t-input v-model="channelText" placeholder="输入模拟消息文本…" class="flex-1" />
        <t-button variant="outline" :loading="channelLoading" @click="runChannelTest">模拟 Webhook</t-button>
      </div>
      <pre v-if="channelOutput" class="json-out">{{ channelOutput }}</pre>
    </div>
  </div>
</template>

<style scoped lang="less">
.integration-settings { display: flex; flex-direction: column; gap: 18px; }
.sec-card {
  padding: 16px 18px;
  border-radius: var(--app-radius-lg);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
  h3 { margin: 0; font-size: 14.5px; font-weight: 600; }
  p, .sub { margin: 4px 0 12px; font-size: 12.5px; color: var(--td-text-color-secondary); }
  code { font-family: var(--app-font-family-mono); font-size: 11.5px; }
}
.sec-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.tools-pills { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.test-form { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.w-200 { width: 180px; }
.w-180 { width: 180px; }
.w-140 { width: 120px; }
.flex-1 { flex: 1; min-width: 160px; }
.json-out {
  margin: 12px 0 0;
  padding: 10px 12px;
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-container);
  border: 1px solid var(--td-component-stroke);
  font-family: var(--app-font-family-mono);
  font-size: 12px;
  max-height: 220px;
  overflow: auto;
}
</style>
