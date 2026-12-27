<script setup lang="ts">
import { MessagePlugin } from "tdesign-vue-next";
import { onMounted, ref, watch } from "vue";

import { createChannel, deleteChannel, listChannels } from "@/api/channels";
import type { ImChannelItem, ImPlatform } from "@/types/api";

const props = defineProps<{ kbId: string }>();

const loading = ref(false);
const saving = ref(false);
const channels = ref<ImChannelItem[]>([]);

const platform = ref<ImPlatform>("feishu");
const name = ref("");
const secretVal = ref("");

function webhookUrl(channelId: string): string {
  const origin = typeof window !== "undefined" ? window.location.origin : "";
  return `${origin}/api/channels/webhook/${channelId}`;
}

async function loadChannels() {
  if (!props.kbId) return;
  loading.value = true;
  try {
    channels.value = await listChannels(props.kbId);
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "加载 IM 渠道失败");
  } finally {
    loading.value = false;
  }
}

async function handleCreate() {
  if (!name.value.trim() || !secretVal.value.trim()) {
    MessagePlugin.warning("请填写渠道名称与签名密钥");
    return;
  }
  const secrets: Record<string, string> =
    platform.value === "feishu"
      ? { encrypt_key: secretVal.value.trim() }
      : platform.value === "dingtalk"
        ? { app_secret: secretVal.value.trim() }
        : { token: secretVal.value.trim() };

  saving.value = true;
  try {
    await createChannel(props.kbId, {
      platform: platform.value,
      name: name.value.trim(),
      secrets,
      enabled: true,
    });
    name.value = "";
    secretVal.value = "";
    MessagePlugin.success("IM 渠道已添加");
    await loadChannels();
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "添加 IM 渠道失败");
  } finally {
    saving.value = false;
  }
}

async function copyWebhook(id: string) {
  try {
    await navigator.clipboard.writeText(webhookUrl(id));
    MessagePlugin.success("Webhook 地址已复制");
  } catch {
    MessagePlugin.warning("复制失败，请手动复制");
  }
}

async function handleDelete(id: string) {
  try {
    await deleteChannel(props.kbId, id);
    MessagePlugin.success("IM 渠道已删除");
    await loadChannels();
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "删除失败");
  }
}

watch(
  () => props.kbId,
  () => void loadChannels(),
);

onMounted(() => void loadChannels());
</script>

<template>
  <section class="panel-card full-span">
    <h3>IM 消息渠道接入（飞书 / 钉钉 / 企业微信）</h3>
    <p class="sub-desc">
      所有 Webhook 请求强制校验平台签名、防重放时间戳与 Nonce，并锁定以受控 RAG 模式回复。
    </p>

    <div class="channel-add-row">
      <t-select v-model="platform" class="plat-select">
        <t-option value="feishu" label="飞书 (Feishu)" />
        <t-option value="dingtalk" label="钉钉 (DingTalk)" />
        <t-option value="wecom" label="企业微信 (WeCom)" />
      </t-select>
      <t-input v-model="name" placeholder="渠道名称（如：研发群答疑机器人）" class="name-input" />
      <t-input
        v-model="secretVal"
        type="password"
        placeholder="签名密钥（encrypt_key / app_secret / token）"
        class="sec-input"
      />
      <t-button theme="primary" :loading="saving" @click="handleCreate">添加渠道</t-button>
    </div>

    <t-loading :loading="loading">
      <div v-if="!channels.length && !loading" class="empty-tip">暂未配置 IM 消息渠道</div>
      <div v-else class="channel-list">
        <div v-for="ch in channels" :key="ch.id" class="channel-row">
          <div>
            <strong>{{ ch.name }}</strong>
            <t-tag size="small" variant="light" style="margin-left: 8px">{{ ch.platform }}</t-tag>
            <div class="webhook-line">
              Webhook：<code>{{ webhookUrl(ch.id) }}</code>
            </div>
          </div>
          <t-space>
            <t-button size="small" variant="outline" @click="copyWebhook(ch.id)">复制地址</t-button>
            <t-button size="small" theme="danger" variant="text" @click="handleDelete(ch.id)">
              删除
            </t-button>
          </t-space>
        </div>
      </div>
    </t-loading>
  </section>
</template>

<style scoped lang="less">
.full-span {
  grid-column: 1 / -1;
}
.sub-desc {
  margin: -6px 0 12px;
  font-size: 12px;
  color: var(--td-text-color-secondary);
}
.channel-add-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}
.plat-select {
  width: 170px;
}
.name-input {
  width: 220px;
}
.sec-input {
  flex: 1;
  min-width: 220px;
}
.empty-tip {
  padding: 16px;
  text-align: center;
  color: var(--td-text-color-secondary);
}
.channel-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.channel-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  flex-wrap: wrap;
  > div {
    min-width: 0;
    flex: 1;
  }
}
.webhook-line {
  margin-top: 4px;
  font-size: 12px;
  color: var(--td-text-color-secondary);
  code {
    word-break: break-all;
  }
}
</style>
