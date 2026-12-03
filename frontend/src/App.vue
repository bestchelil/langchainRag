<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import enUSConfig from "tdesign-vue-next/esm/locale/en_US";
import zhCNConfig from "tdesign-vue-next/esm/locale/zh_CN";

const { locale } = useI18n();
const tdGlobalConfig = computed(() => (locale.value === "en-US" ? enUSConfig : zhCNConfig));
</script>

<template>
  <t-config-provider :globalConfig="tdGlobalConfig">
    <RouterView />
  </t-config-provider>
</template>
