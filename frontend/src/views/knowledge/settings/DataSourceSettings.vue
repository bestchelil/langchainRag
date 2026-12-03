<script setup lang="ts">
import { onMounted, ref } from "vue";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import {
  createConnector,
  deleteConnector,
  listConnectorJobs,
  listConnectors,
  triggerConnectorSync,
} from "@/api/datasource";
import EmptyState from "@/components/EmptyState.vue";
import StatusBadge from "@/components/StatusBadge.vue";
import type { ConnectorItem, SyncJobItem } from "@/types/api";
import { ApiError } from "@/utils/request";

const props = defineProps<{ kbId: string }>();

const connectors = ref<ConnectorItem[]>([]);
const loading = ref(false);
const createOpen = ref(false);
const creating = ref(false);
const syncingId = ref<string | null>(null);

const form = ref({
  connector_type: "local_dir" as "local_dir" | "github" | "rss" | "feishu" | "notion",
  name: "",
  path: "",
  cron_expr: "",
  enabled: true,
});

const jobsOpen = ref(false);
const jobsLoading = ref(false);
const jobsList = ref<SyncJobItem[]>([]);
const jobsTitle = ref("");

async function load() {
  loading.value = true;
  try {
    connectors.value = await listConnectors(props.kbId);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载数据源失败");
  } finally {
    loading.value = false;
  }
}

async function handleCreate() {
  if (!form.value.name.trim()) {
    MessagePlugin.warning("请输入数据源名称");
    return;
  }
  creating.value = true;
  try {
    const config: Record<string, unknown> =
      form.value.connector_type === "local_dir" ? { path: form.value.path.trim() } : {};
    await createConnector(props.kbId, {
      connector_type: form.value.connector_type,
      name: form.value.name.trim(),
      config,
      cron_expr: form.value.cron_expr.trim() || null,
      enabled: form.value.enabled,
    });
    MessagePlugin.success("数据源已创建");
    createOpen.value = false;
    form.value = { connector_type: "local_dir", name: "", path: "", cron_expr: "", enabled: true };
    await load();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "创建失败");
  } finally {
    creating.value = false;
  }
}

async function handleSync(item: ConnectorItem) {
  syncingId.value = item.id;
  try {
    const res = await triggerConnectorSync(props.kbId, item.id);
    MessagePlugin.success(`同步完成（新增 ${res.added_count} / 更新 ${res.updated_count} / 删除 ${res.deleted_count}）`);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "同步失败");
  } finally {
    syncingId.value = null;
  }
}

async function openJobs(item: ConnectorItem) {
  jobsTitle.value = `${item.name} · 同步日志`;
  jobsOpen.value = true;
  jobsLoading.value = true;
  try {
    jobsList.value = await listConnectorJobs(props.kbId, item.id);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "读取同步日志失败");
  } finally {
    jobsLoading.value = false;
  }
}

function handleDelete(item: ConnectorItem) {
  const dlg = DialogPlugin.confirm({
    header: "删除数据源",
    body: `确定删除数据源「${item.name}」吗？`,
    theme: "danger",
    onConfirm: async () => {
      try {
        await deleteConnector(props.kbId, item.id);
        MessagePlugin.success("已删除数据源");
        dlg.destroy();
        await load();
      } catch (err) {
        MessagePlugin.error(err instanceof ApiError ? err.message : "删除失败");
      }
    },
  });
}

onMounted(() => void load());
</script>

<template>
  <div class="ds-settings">
    <div class="toolbar">
      <p class="hint">配置外部或本地数据源增量同步任务（后端当前已实现 <code>local_dir</code> 增量扫描，其余类型预留校验提示）。</p>
      <t-button theme="primary" @click="createOpen = true">
        <template #icon><t-icon name="add" /></template>
        添加数据源
      </t-button>
    </div>

    <t-loading :loading="loading">
      <EmptyState
        v-if="connectors.length === 0"
        icon="link"
        title="暂未配置数据源"
        description="添加本地目录同步任务，自动比对 SHA-256 增量入库与失效清理"
      />
      <div v-else class="conn-list">
        <div v-for="c in connectors" :key="c.id" class="conn-card">
          <div>
            <div class="conn-title">
              <strong>{{ c.name }}</strong>
              <t-tag size="small" variant="light" theme="primary">{{ c.connector_type }}</t-tag>
              <t-tag size="small" :theme="c.enabled ? 'success' : 'default'" variant="outline">
                {{ c.enabled ? "已启用" : "已停用" }}
              </t-tag>
            </div>
            <span v-if="c.cron_expr" class="cron-text">Cron: {{ c.cron_expr }}</span>
          </div>
          <t-space size="small">
            <t-button size="small" variant="outline" :loading="syncingId === c.id" @click="handleSync(c)">
              立即同步
            </t-button>
            <t-button size="small" variant="text" @click="openJobs(c)">同步日志</t-button>
            <t-button size="small" variant="text" theme="danger" @click="handleDelete(c)">删除</t-button>
          </t-space>
        </div>
      </div>
    </t-loading>

    <t-dialog
      v-model:visible="createOpen"
      header="添加数据源连接器"
      width="460px"
      :confirm-btn="{ content: '创建', loading: creating }"
      @confirm="handleCreate"
    >
      <t-form layout="vertical">
        <t-form-item label="连接器类型">
          <t-select v-model="form.connector_type">
            <t-option value="local_dir" label="本地目录 (local_dir)" />
            <t-option value="github" label="GitHub (预留)" />
            <t-option value="rss" label="RSS (预留)" />
            <t-option value="feishu" label="飞书 (预留)" />
            <t-option value="notion" label="Notion (预留)" />
          </t-select>
        </t-form-item>
        <t-form-item label="名称" requiredMark>
          <t-input v-model="form.name" placeholder="如：团队本地规范目录" />
        </t-form-item>
        <t-form-item v-if="form.connector_type === 'local_dir'" label="服务端目录路径">
          <t-input v-model="form.path" placeholder="如：/data/sync_docs" />
        </t-form-item>
        <t-form-item label="定时表达式 (可选)">
          <t-input v-model="form.cron_expr" placeholder="如：0 */2 * * *" />
        </t-form-item>
      </t-form>
    </t-dialog>

    <t-drawer v-model:visible="jobsOpen" :header="jobsTitle" size="520px">
      <t-loading :loading="jobsLoading">
        <EmptyState v-if="jobsList.length === 0" icon="history" title="暂无同步记录" />
        <div v-else class="jobs-list">
          <div v-for="j in jobsList" :key="j.id" class="job-item">
            <div class="job-head">
              <StatusBadge :status="j.status" />
              <span class="job-time">{{ j.created_at }}</span>
            </div>
            <div class="job-counts">
              新增 {{ j.added_count }} · 更新 {{ j.updated_count }} · 删除 {{ j.deleted_count }}
            </div>
            <p v-if="j.error_message" class="err-msg">{{ j.error_message }}</p>
          </div>
        </div>
      </t-loading>
    </t-drawer>
  </div>
</template>

<style scoped lang="less">
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}
.hint { margin: 0; font-size: 13px; color: var(--td-text-color-secondary); }
.conn-list, .jobs-list { display: flex; flex-direction: column; gap: 10px; }
.conn-card, .job-item {
  padding: 14px 16px;
  border-radius: var(--app-radius-lg);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-container);
}
.conn-card {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.conn-title, .job-head { display: flex; align-items: center; gap: 8px; }
.cron-text, .job-time { font-size: 12px; color: var(--td-text-color-placeholder); }
.job-counts { margin-top: 6px; font-size: 13px; color: var(--td-text-color-secondary); }
.err-msg { margin: 4px 0 0; font-size: 12px; color: var(--td-error-color); }
</style>
