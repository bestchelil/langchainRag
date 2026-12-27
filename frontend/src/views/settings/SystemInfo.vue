<script setup lang="ts">
import { onMounted, ref } from "vue";
import { fetchDependenciesHealth } from "@/api/system";
import type { DependenciesHealth } from "@/types/api";

const health = ref<DependenciesHealth | null>(null);
const loading = ref(false);
const error = ref("");

async function refresh() {
  loading.value = true;
  error.value = "";
  try {
    health.value = await fetchDependenciesHealth();
  } catch (err) {
    error.value = err instanceof Error ? err.message : "检查健康状态失败";
  } finally {
    loading.value = false;
  }
}

onMounted(() => void refresh());
</script>

<template>
  <div class="sys-info">
    <div class="sys-head">
      <div>
        <h3>后端依赖实时健康检查</h3>
        <p>对应接口 <code>GET /health/dependencies</code></p>
      </div>
      <t-button size="small" variant="outline" :loading="loading" @click="refresh">重新检测</t-button>
    </div>

    <t-alert v-if="error" theme="error" :message="error" />

    <div v-else-if="health" class="health-grid">
      <div class="health-card">
        <span>总体状态</span>
        <t-tag :theme="health.status === 'ok' ? 'success' : 'danger'" variant="light">{{ health.status }}</t-tag>
      </div>
      <div class="health-card">
        <span>MySQL 数据库</span>
        <t-tag :theme="health.checks.database === 'up' ? 'success' : 'danger'" variant="light">{{ health.checks.database }}</t-tag>
      </div>
      <div class="health-card">
        <span>Redis Broker</span>
        <t-tag :theme="health.checks.broker === 'up' ? 'success' : 'danger'" variant="light">{{ health.checks.broker }}</t-tag>
      </div>
      <div class="health-card">
        <span>Milvus 向量库</span>
        <t-tag :theme="health.checks.vector_store === 'up' ? 'success' : 'danger'" variant="light">{{ health.checks.vector_store }}</t-tag>
      </div>
      <div class="health-card">
        <span>Celery Worker</span>
        <t-tag :theme="health.checks.worker === 'up' ? 'success' : 'warning'" variant="light">{{ health.checks.worker }}</t-tag>
      </div>
      <div class="health-card">
        <span>LLM 探测</span>
        <t-tag variant="outline">{{ health.model }}</t-tag>
      </div>
    </div>
  </div>
</template>

<style scoped lang="less">
.sys-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
  h3 { margin: 0; font-size: 14.5px; }
  p { margin: 4px 0 0; font-size: 12.5px; color: var(--td-text-color-secondary); }
}
.health-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.health-card {
  padding: 14px 16px;
  border: 1px solid var(--rh-hairline-strong);
  background: var(--td-bg-color-secondarycontainer);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
  font-size: 13px;
  :deep(.t-tag) {
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    font-family: var(--app-font-family-mono);
    font-variant-numeric: tabular-nums;
  }
}
@media (max-width: 600px) {
  .health-grid {
    grid-template-columns: 1fr;
  }
}
</style>
