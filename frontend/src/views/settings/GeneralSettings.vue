<script setup lang="ts">
import { useI18n } from "vue-i18n";

import { saveLocale, type SupportedLocale } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import { useSettingsStore } from "@/stores/settings";
import { useUIStore } from "@/stores/ui";

const { t, locale } = useI18n();
const authStore = useAuthStore();
const uiStore = useUIStore();
const settingsStore = useSettingsStore();

function onLocaleChange(val: string | number) {
  const next: SupportedLocale = val === "en-US" ? "en-US" : "zh-CN";
  locale.value = next;
  saveLocale(next);
}
</script>

<template>
  <div class="settings-section">
    <div class="sec-block">
      <h3>当前账号</h3>
      <div class="account-box">
        <div class="account-row">
          <span>用户名</span>
          <strong>{{ authStore.username }}</strong>
        </div>
        <div class="account-row">
          <span>用户 ID</span>
          <code>{{ authStore.userId }}</code>
        </div>
        <div class="account-row">
          <span>系统角色</span>
          <t-tag size="small" theme="primary" variant="light">{{ authStore.roleLabel }}</t-tag>
        </div>
        <div v-if="authStore.tenantId" class="account-row">
          <span>租户 ID</span>
          <code>{{ authStore.tenantId }}</code>
        </div>
      </div>
    </div>

    <div class="sec-block">
      <h3>外观与语言</h3>
      <t-form label-align="top">
        <t-form-item :label="t('settings.theme')">
          <t-radio-group
            :value="uiStore.themeMode"
            variant="default-filled"
            @change="(v: string | number) => uiStore.setTheme(v === 'dark' ? 'dark' : 'light')"
          >
            <t-radio-button value="light">{{ t("settings.themeLight") }}</t-radio-button>
            <t-radio-button value="dark">{{ t("settings.themeDark") }}</t-radio-button>
          </t-radio-group>
        </t-form-item>

        <t-form-item :label="t('settings.language')">
          <t-radio-group :value="locale" variant="default-filled" @change="onLocaleChange">
            <t-radio-button value="zh-CN">简体中文</t-radio-button>
            <t-radio-button value="en-US">English</t-radio-button>
          </t-radio-group>
        </t-form-item>
      </t-form>
    </div>

    <div class="sec-block">
      <h3>对话与检索默认参数</h3>
      <t-form label-align="top">
        <t-form-item label="新建对话默认模式">
          <t-radio-group v-model="settingsStore.chatMode" variant="default-filled">
            <t-radio-button value="rag">RAG + Graph 融合问答</t-radio-button>
            <t-radio-button value="react">ReAct 智能体推理</t-radio-button>
          </t-radio-group>
        </t-form-item>
        <t-form-item label="快速问答召回数量 (top_k)">
          <div class="topk-slider-field">
            <div class="topk-slider-wrap">
              <t-slider
                :value="settingsStore.askTopK"
                :min="1"
                :max="20"
                :step="1"
                :marks="{ 1: '1', 5: '5', 10: '10', 15: '15', 20: '20' }"
                :label="'${value} 条'"
                @change="(v: number | number[]) => { if (typeof v === 'number') settingsStore.askTopK = v; }"
              />
            </div>
            <span class="topk-readout rh-mono tabular-nums" aria-live="polite">
              {{ String(settingsStore.askTopK).padStart(2, "0") }}
            </span>
          </div>
        </t-form-item>
      </t-form>
    </div>
  </div>
</template>

<style scoped lang="less">
.settings-section {
  display: flex;
  flex-direction: column;
  gap: 22px;
}
.sec-block {
  h3 {
    margin: 0 0 12px;
    font-size: 13.5px;
    font-weight: 800;
    letter-spacing: -0.01em;
    color: var(--rh-ink);
  }
}
.account-box {
  border: 1px solid var(--rh-hairline-strong);
  background: var(--td-bg-color-secondarycontainer);
  padding: 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.account-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 13px;
  span {
    color: var(--td-text-color-secondary);
  }
  code {
    font-family: var(--app-font-family-mono);
    font-size: 12px;
    word-break: break-all;
  }
}
.topk-slider-field {
  display: flex;
  align-items: flex-start;
  gap: 16px;
  width: 100%;
  max-width: 380px;
}
.topk-slider-wrap {
  flex: 1;
  min-width: 180px;
  padding: 8px 4px 20px;
}
.topk-readout {
  flex: 0 0 42px;
  height: 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--rh-ink);
  color: var(--rh-lime);
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.04em;
  box-shadow: inset 0 -2px rgba(255, 255, 255, 0.14);
}
:root[theme-mode="dark"] .topk-readout {
  background: var(--rh-orange);
  color: #111214;
  box-shadow: none;
}
</style>
