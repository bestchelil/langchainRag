<script setup lang="ts">
import { MessagePlugin } from "tdesign-vue-next";
import { computed, onMounted, ref, watch } from "vue";

import {
  createConnector,
  deleteConnector,
  listConnectorJobs,
  listConnectors,
  triggerConnectorSync,
  updateConnector,
} from "@/api/connectors";
import type { ConnectorItem, SyncJobItem } from "@/types/api";

const props = defineProps<{ kbId: string }>();

const loading = ref(false);
const syncingId = ref<string | null>(null);
const connectors = ref<ConnectorItem[]>([]);

const editorVisible = ref(false);
const saving = ref(false);
const editingId = ref<string | null>(null);

const jobsVisible = ref(false);
const jobsLoading = ref(false);
const jobsConnector = ref<ConnectorItem | null>(null);
const jobs = ref<SyncJobItem[]>([]);

const deleteVisible = ref(false);
const deleteTarget = ref<ConnectorItem | null>(null);
const deleteSourcesFlag = ref(false);
const deleting = ref(false);

const formEnabled = ref(true);

const formState = ref({
  connector_type: "local_dir" as "local_dir" | "web_crawl" | "s3" | "notion",
  name: "",
  cron_expr: "",
  local_path: "",
  local_extensions: ".txt, .md, .pdf, .docx, .html",
  local_recursive: true,
  local_max_files: 200,
  web_urls: "",
  web_allowed_domains: "",
  web_max_pages: 20,
  web_max_depth: 1,
  web_timeout_sec: 10,
  web_bearer_token: "",
  clear_bearer_token: false,
  existing_masked_token: "",
  s3_bucket: "",
  s3_prefix: "",
  s3_region: "us-east-1",
  s3_endpoint_url: "",
  s3_access_key_id: "",
  s3_secret_access_key: "",
  s3_masked_ak: "",
  s3_masked_sk: "",
  s3_clear_secrets: false,
  notion_database_ids: "",
  notion_page_ids: "",
  notion_max_pages: 100,
  notion_token: "",
  notion_masked_token: "",
  notion_clear_token: false,
});

const isEditing = computed(() => Boolean(editingId.value));

function statusTheme(status?: string | null): "success" | "warning" | "danger" | "default" {
  if (status === "success") return "success";
  if (status === "partial_failed" || status === "running" || status === "pending") return "warning";
  if (status === "failed") return "danger";
  return "default";
}

function formatTime(iso?: string | null): string {
  if (!iso) return "从未同步";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

async function loadConnectors() {
  if (!props.kbId) return;
  loading.value = true;
  try {
    connectors.value = await listConnectors(props.kbId);
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "加载数据源连接器失败");
  } finally {
    loading.value = false;
  }
}

function openCreate() {
  editingId.value = null;
  formState.value.connector_type = "local_dir";
  formState.value.name = "";
  formState.value.cron_expr = "";
  formEnabled.value = true;
  formState.value.local_path = "";
  formState.value.local_extensions = ".txt, .md, .pdf, .docx, .html";
  formState.value.local_recursive = true;
  formState.value.local_max_files = 200;
  formState.value.web_urls = "";
  formState.value.web_allowed_domains = "";
  formState.value.web_max_pages = 20;
  formState.value.web_max_depth = 1;
  formState.value.web_timeout_sec = 10;
  formState.value.web_bearer_token = "";
  formState.value.clear_bearer_token = false;
  formState.value.existing_masked_token = "";
  formState.value.s3_bucket = "";
  formState.value.s3_prefix = "";
  formState.value.s3_region = "us-east-1";
  formState.value.s3_endpoint_url = "";
  formState.value.s3_access_key_id = "";
  formState.value.s3_secret_access_key = "";
  formState.value.s3_masked_ak = "";
  formState.value.s3_masked_sk = "";
  formState.value.s3_clear_secrets = false;
  formState.value.notion_database_ids = "";
  formState.value.notion_page_ids = "";
  formState.value.notion_max_pages = 100;
  formState.value.notion_token = "";
  formState.value.notion_masked_token = "";
  formState.value.notion_clear_token = false;
  editorVisible.value = true;
}

function openEdit(item: ConnectorItem) {
  editingId.value = item.id;
  if (
    item.connector_type === "web_crawl" ||
    item.connector_type === "s3" ||
    item.connector_type === "notion"
  ) {
    formState.value.connector_type = item.connector_type;
  } else {
    formState.value.connector_type = "local_dir";
  }
  formState.value.name = item.name;
  formState.value.cron_expr = String(item.cron_expr || "");
  formEnabled.value = item.enabled;
  const cfg = item.config || {};
  if (formState.value.connector_type === "local_dir") {
    formState.value.local_path = String(cfg.path || "");
    formState.value.local_extensions = Array.isArray(cfg.extensions)
      ? cfg.extensions.join(", ")
      : ".txt, .md, .pdf, .docx, .html";
    formState.value.local_recursive = cfg.recursive !== false;
    formState.value.local_max_files = Number(cfg.max_files || 200);
  } else if (formState.value.connector_type === "web_crawl") {
    formState.value.web_urls = Array.isArray(cfg.urls) ? cfg.urls.join("\n") : "";
    formState.value.web_allowed_domains = Array.isArray(cfg.allowed_domains)
      ? cfg.allowed_domains.join(", ")
      : "";
    formState.value.web_max_pages = Number(cfg.max_pages || 20);
    formState.value.web_max_depth = Number(cfg.max_depth ?? 1);
    formState.value.web_timeout_sec = Number(cfg.timeout_sec || 10);
    const masked = String(item.secrets_masked?.bearer_token || "");
    formState.value.existing_masked_token = masked;
    formState.value.web_bearer_token = masked;
    formState.value.clear_bearer_token = false;
  } else if (formState.value.connector_type === "s3") {
    formState.value.s3_bucket = String(cfg.bucket || "");
    formState.value.s3_prefix = String(cfg.prefix || "");
    formState.value.s3_region = String(cfg.region || "us-east-1");
    formState.value.s3_endpoint_url = String(cfg.endpoint_url || "");
    formState.value.s3_masked_ak = String(item.secrets_masked?.access_key_id || "");
    formState.value.s3_masked_sk = String(item.secrets_masked?.secret_access_key || "");
    formState.value.s3_access_key_id = formState.value.s3_masked_ak;
    formState.value.s3_secret_access_key = formState.value.s3_masked_sk;
    formState.value.s3_clear_secrets = false;
  } else {
    formState.value.notion_database_ids = Array.isArray(cfg.database_ids)
      ? cfg.database_ids.join(", ")
      : "";
    formState.value.notion_page_ids = Array.isArray(cfg.page_ids) ? cfg.page_ids.join(", ") : "";
    formState.value.notion_max_pages = Number(cfg.max_pages || 100);
    formState.value.notion_masked_token = String(item.secrets_masked?.integration_token || "");
    formState.value.notion_token = formState.value.notion_masked_token;
    formState.value.notion_clear_token = false;
  }
  editorVisible.value = true;
}

async function handleSave() {
  if (!formState.value.name.trim()) {
    MessagePlugin.warning("请填写连接器名称");
    return;
  }
  let config: Record<string, unknown>;
  if (formState.value.connector_type === "local_dir") {
    config = {
      path: formState.value.local_path.trim(),
      extensions: formState.value.local_extensions
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      recursive: formState.value.local_recursive,
      max_files: formState.value.local_max_files,
    };
  } else if (formState.value.connector_type === "web_crawl") {
    config = {
      urls: formState.value.web_urls
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean),
      allowed_domains: formState.value.web_allowed_domains
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      max_pages: formState.value.web_max_pages,
      max_depth: formState.value.web_max_depth,
      timeout_sec: formState.value.web_timeout_sec,
    };
  } else if (formState.value.connector_type === "s3") {
    config = {
      bucket: formState.value.s3_bucket.trim(),
      prefix: formState.value.s3_prefix.trim(),
      region: formState.value.s3_region.trim() || "us-east-1",
      endpoint_url: formState.value.s3_endpoint_url.trim(),
    };
  } else {
    config = {
      database_ids: formState.value.notion_database_ids
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      page_ids: formState.value.notion_page_ids
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      max_pages: formState.value.notion_max_pages,
    };
  }

  saving.value = true;
  try {
    if (!editingId.value) {
      const secrets: Record<string, unknown> = {};
      if (formState.value.connector_type === "web_crawl" && formState.value.web_bearer_token.trim()) {
        secrets.bearer_token = formState.value.web_bearer_token.trim();
      } else if (formState.value.connector_type === "s3") {
        if (formState.value.s3_access_key_id.trim()) {
          secrets.access_key_id = formState.value.s3_access_key_id.trim();
        }
        if (formState.value.s3_secret_access_key.trim()) {
          secrets.secret_access_key = formState.value.s3_secret_access_key.trim();
        }
      } else if (formState.value.connector_type === "notion" && formState.value.notion_token.trim()) {
        secrets.integration_token = formState.value.notion_token.trim();
      }
      await createConnector(props.kbId, {
        connector_type: formState.value.connector_type,
        name: formState.value.name.trim(),
        config,
        secrets,
        cron_expr: formState.value.cron_expr.trim() || null,
        enabled: formEnabled.value,
      });
      MessagePlugin.success("连接器已创建");
    } else {
      const secrets: Record<string, unknown> = {};
      const clearSecrets: string[] = [];
      if (formState.value.connector_type === "web_crawl") {
        if (formState.value.clear_bearer_token) {
          clearSecrets.push("bearer_token");
        } else if (
          formState.value.web_bearer_token.trim() &&
          formState.value.web_bearer_token.trim() !== formState.value.existing_masked_token
        ) {
          secrets.bearer_token = formState.value.web_bearer_token.trim();
        }
      } else if (formState.value.connector_type === "s3") {
        if (formState.value.s3_clear_secrets) {
          clearSecrets.push("access_key_id", "secret_access_key");
        } else {
          if (
            formState.value.s3_access_key_id.trim() &&
            formState.value.s3_access_key_id.trim() !== formState.value.s3_masked_ak
          ) {
            secrets.access_key_id = formState.value.s3_access_key_id.trim();
          }
          if (
            formState.value.s3_secret_access_key.trim() &&
            formState.value.s3_secret_access_key.trim() !== formState.value.s3_masked_sk
          ) {
            secrets.secret_access_key = formState.value.s3_secret_access_key.trim();
          }
        }
      } else if (formState.value.connector_type === "notion") {
        if (formState.value.notion_clear_token) {
          clearSecrets.push("integration_token");
        } else if (
          formState.value.notion_token.trim() &&
          formState.value.notion_token.trim() !== formState.value.notion_masked_token
        ) {
          secrets.integration_token = formState.value.notion_token.trim();
        }
      }
      await updateConnector(props.kbId, editingId.value, {
        name: formState.value.name.trim(),
        config,
        secrets: Object.keys(secrets).length ? secrets : undefined,
        clear_secrets: clearSecrets.length ? clearSecrets : undefined,
        cron_expr: formState.value.cron_expr.trim() || "",
        enabled: formEnabled.value,
      });
      MessagePlugin.success("连接器已更新");
    }
    editorVisible.value = false;
    await loadConnectors();
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "保存连接器失败");
  } finally {
    saving.value = false;
  }
}

async function handleToggleEnabled(item: ConnectorItem, val: boolean) {
  try {
    await updateConnector(props.kbId, item.id, { enabled: val });
    item.enabled = val;
    MessagePlugin.success(val ? "连接器已启用" : "连接器已禁用");
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "更新状态失败");
  }
}

async function handleSync(item: ConnectorItem) {
  syncingId.value = item.id;
  try {
    const job = await triggerConnectorSync(props.kbId, item.id, false);
    MessagePlugin.success(
      `同步完成（${job.status}）：新增 ${job.added_count} / 更新 ${job.updated_count} / 跳过 ${job.skipped_count} / 删除 ${job.deleted_count}`,
    );
    await loadConnectors();
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "触发同步失败");
  } finally {
    syncingId.value = null;
  }
}

async function openJobs(item: ConnectorItem) {
  jobsConnector.value = item;
  jobsVisible.value = true;
  jobsLoading.value = true;
  try {
    jobs.value = await listConnectorJobs(props.kbId, item.id, 20);
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "获取同步记录失败");
  } finally {
    jobsLoading.value = false;
  }
}

function openDelete(item: ConnectorItem) {
  deleteTarget.value = item;
  deleteSourcesFlag.value = false;
  deleteVisible.value = true;
}

async function confirmDelete() {
  if (!deleteTarget.value) return;
  deleting.value = true;
  try {
    await deleteConnector(props.kbId, deleteTarget.value.id, deleteSourcesFlag.value);
    MessagePlugin.success("连接器已删除");
    deleteVisible.value = false;
    await loadConnectors();
  } catch (err) {
    MessagePlugin.error(err instanceof Error ? err.message : "删除连接器失败");
  } finally {
    deleting.value = false;
  }
}

watch(
  () => props.kbId,
  () => {
    void loadConnectors();
  },
);

onMounted(() => {
  void loadConnectors();
});
</script>

<template>
  <div class="connector-manager">
    <div class="toolbar">
      <div class="toolbar-desc">
        <t-alert theme="info" :close="false">
          <template #message>
            外部数据源统一经由标准解析、父子切分、Milvus 增量写入、GraphRAG 与 Auto-Wiki 管道入库；凭据均加密存储且仅返回脱敏掩码。
          </template>
        </t-alert>
      </div>
      <t-space>
        <t-button variant="outline" :loading="loading" @click="loadConnectors">
          <template #icon><t-icon name="refresh" /></template>
          刷新
        </t-button>
        <t-button theme="primary" @click="openCreate">
          <template #icon><t-icon name="add" /></template>
          新建数据源
        </t-button>
      </t-space>
    </div>

    <t-loading :loading="loading">
      <div v-if="!connectors.length && !loading" class="empty-box">
        <p>暂未配置外部数据源连接器。</p>
        <t-button theme="primary" variant="outline" @click="openCreate">添加第一个数据源</t-button>
      </div>

      <div v-else class="connector-list">
        <div v-for="item in connectors" :key="item.id" class="connector-card">
          <div class="card-main">
            <div class="card-title-row">
              <strong>{{ item.name }}</strong>
              <t-tag size="small" variant="light">{{ item.connector_type }}</t-tag>
              <t-tag size="small" :theme="statusTheme(item.last_sync_status)">
                {{ item.last_sync_status || "未同步" }}
              </t-tag>
              <t-tag v-if="item.secret_keys.length" size="small" theme="warning" variant="outline">
                已配置凭据 ({{ item.secret_keys.join(", ") }})
              </t-tag>
            </div>
            <div class="card-meta">
              <span v-if="item.connector_type === 'local_dir'">
                目录：<code>{{ item.config.path }}</code>
              </span>
              <span v-else-if="item.connector_type === 'web_crawl'">
                起始 URL：<code>{{ Array.isArray(item.config.urls) ? item.config.urls.join(", ") : "" }}</code>
              </span>
              <span v-else-if="item.connector_type === 's3'">
                Bucket：<code>{{ item.config.bucket }}</code><template v-if="item.config.prefix"> / <code>{{ item.config.prefix }}</code></template> ({{ item.config.region || "us-east-1" }})
              </span>
              <span v-else>
                Database / Page IDs：<code>{{ [
                  ...(Array.isArray(item.config.database_ids) ? item.config.database_ids : []),
                  ...(Array.isArray(item.config.page_ids) ? item.config.page_ids : []),
                ].join(", ") || "全部可见页面" }}</code>
              </span>
              <span>最近同步：{{ formatTime(item.last_sync_at) }}</span>
            </div>
            <div v-if="item.last_error" class="card-error">最近错误：{{ item.last_error }}</div>
          </div>

          <div class="card-actions">
            <t-switch
              :value="item.enabled"
              @change="(val: boolean) => handleToggleEnabled(item, Boolean(val))"
            />
            <t-button
              size="small"
              theme="primary"
              :disabled="!item.enabled"
              :loading="syncingId === item.id"
              @click="handleSync(item)"
            >
              立即同步
            </t-button>
            <t-button size="small" variant="outline" @click="openJobs(item)">同步记录</t-button>
            <t-button size="small" variant="outline" @click="openEdit(item)">编辑</t-button>
            <t-button size="small" theme="danger" variant="text" @click="openDelete(item)">删除</t-button>
          </div>
        </div>
      </div>
    </t-loading>

    <t-dialog
      v-model:visible="editorVisible"
      :header="isEditing ? '编辑数据源连接器' : '新建数据源连接器'"
      width="620px"
      :confirm-btn="{ content: '保存', loading: saving }"
      @confirm="handleSave"
    >
      <t-form label-align="top">
        <t-form-item label="连接器类型">
          <t-select v-model="formState.connector_type" :disabled="isEditing">
            <t-option value="local_dir" label="本地沙箱目录 (local_dir)" />
            <t-option value="web_crawl" label="受控网页抓取 (web_crawl)" />
            <t-option value="s3" label="S3 / MinIO 对象存储 (s3)" />
            <t-option value="notion" label="Notion 协同文档 (notion)" />
          </t-select>
        </t-form-item>
        <t-form-item label="连接器名称">
          <t-input v-model="formState.name" placeholder="例如：产品文档目录 / 官方帮助中心" />
        </t-form-item>

        <template v-if="formState.connector_type === 'local_dir'">
          <t-form-item label="目录路径（位于服务端允许的沙箱根目录内）">
            <t-input v-model="formState.local_path" placeholder="例如：docs_bundle 或允许根目录内的绝对路径" />
          </t-form-item>
          <t-form-item label="允许扩展名（逗号分隔）">
            <t-input v-model="formState.local_extensions" />
          </t-form-item>
          <t-form-item label="同步选项">
            <t-space align="center" break-line>
              <t-checkbox v-model="formState.local_recursive">递归扫描子目录</t-checkbox>
              <span>单次上限</span>
              <t-input-number v-model="formState.local_max_files" :min="1" :max="2000" />
            </t-space>
          </t-form-item>
        </template>

        <template v-else-if="formState.connector_type === 'web_crawl'">
          <t-form-item label="起始公网 URL（每行一个）">
            <t-textarea
              v-model="formState.web_urls"
              :autosize="{ minRows: 2, maxRows: 5 }"
              placeholder="https://docs.example.com/guide"
            />
          </t-form-item>
          <t-form-item label="允许域名白名单（逗号分隔，留空默认限定起始域名）">
            <t-input v-model="formState.web_allowed_domains" placeholder="docs.example.com" />
          </t-form-item>
          <t-form-item label="抓取限制">
            <div class="form-grid-3">
              <label class="mini-field">
                <span>最大页数 (1–500)</span>
                <t-input-number v-model="formState.web_max_pages" :min="1" :max="500" style="width: 100%" />
              </label>
              <label class="mini-field">
                <span>抓取深度 (0–3)</span>
                <t-input-number v-model="formState.web_max_depth" :min="0" :max="3" style="width: 100%" />
              </label>
              <label class="mini-field">
                <span>超时秒数 (1–60)</span>
                <t-input-number v-model="formState.web_timeout_sec" :min="1" :max="60" style="width: 100%" />
              </label>
            </div>
          </t-form-item>
          <t-form-item label="Bearer Token（可选，加密存储；留空或保持掩码则不修改）">
            <t-space direction="vertical" size="small" style="width: 100%">
              <t-input
                v-model="formState.web_bearer_token"
                type="password"
                :disabled="formState.clear_bearer_token"
                placeholder="输入新 Token 或保留掩码"
              />
              <t-checkbox v-if="isEditing && formState.existing_masked_token" v-model="formState.clear_bearer_token">
                清除已保存的 Token
              </t-checkbox>
            </t-space>
          </t-form-item>
        </template>

        <template v-else-if="formState.connector_type === 's3'">
          <t-form-item label="Bucket 名称">
            <t-input v-model="formState.s3_bucket" placeholder="例如：company-kb-docs" />
          </t-form-item>
          <t-form-item label="对象前缀与 Region">
            <div class="form-grid-2">
              <t-input v-model="formState.s3_prefix" placeholder="prefix（可选，如 manuals/）" />
              <t-input v-model="formState.s3_region" placeholder="us-east-1" />
            </div>
          </t-form-item>
          <t-form-item label="自定义 Endpoint URL（兼容 MinIO/OSS，可选）">
            <t-input v-model="formState.s3_endpoint_url" placeholder="https://s3.example.com" />
          </t-form-item>
          <t-form-item label="Access Key ID / Secret Access Key（加密存储）">
            <t-space direction="vertical" style="width: 100%">
              <t-input v-model="formState.s3_access_key_id" type="password" placeholder="Access Key ID" />
              <t-input v-model="formState.s3_secret_access_key" type="password" placeholder="Secret Access Key" />
              <t-checkbox v-if="isEditing && (formState.s3_masked_ak || formState.s3_masked_sk)" v-model="formState.s3_clear_secrets">
                清除已保存的 S3 凭据
              </t-checkbox>
            </t-space>
          </t-form-item>
        </template>

        <template v-else>
          <t-form-item label="Database IDs（逗号分隔，留空则拉取集成可见全部页面）">
            <t-input v-model="formState.notion_database_ids" placeholder="db_id_1, db_id_2" />
          </t-form-item>
          <t-form-item label="指定 Page IDs（逗号分隔，可选）">
            <t-input v-model="formState.notion_page_ids" placeholder="page_id_1, page_id_2" />
          </t-form-item>
          <t-form-item label="Integration Token（加密存储）">
            <t-space direction="vertical" size="small" style="width: 100%">
              <t-input v-model="formState.notion_token" type="password" placeholder="secret_xxx" />
              <t-checkbox v-if="isEditing && formState.notion_masked_token" v-model="formState.notion_clear_token">
                清除已保存的 Integration Token
              </t-checkbox>
            </t-space>
          </t-form-item>
        </template>

        <t-form-item label="定时同步 Cron 表达式（可选，5 段 UTC 格式，如 */30 * * * *）">
          <t-input v-model="formState.cron_expr" placeholder="留空表示仅手动同步" />
        </t-form-item>

        <t-form-item label="启用状态">
          <t-checkbox v-model="formEnabled">启用该连接器</t-checkbox>
        </t-form-item>
      </t-form>
    </t-dialog>

    <t-dialog
      v-model:visible="jobsVisible"
      :header="`同步历史 - ${jobsConnector?.name || ''}`"
      width="760px"
      :footer="false"
    >
      <t-loading :loading="jobsLoading">
        <div v-if="!jobs.length && !jobsLoading" class="empty-box">暂无同步记录</div>
        <div v-else class="job-list">
          <div v-for="j in jobs" :key="j.id" class="job-row">
            <div class="job-top">
              <t-tag size="small" :theme="statusTheme(j.status)">{{ j.status }}</t-tag>
              <span>触发：{{ j.trigger_type }}</span>
              <span>扫描 {{ j.scanned_count }} | 新增 {{ j.added_count }} | 更新 {{ j.updated_count }} | 跳过 {{ j.skipped_count }} | 删除 {{ j.deleted_count }} | 失败 {{ j.failed_count }}</span>
              <span class="job-time">{{ formatTime(j.created_at) }}</span>
            </div>
            <div v-if="j.error_message" class="card-error">{{ j.error_message }}</div>
          </div>
        </div>
      </t-loading>
    </t-dialog>

    <t-dialog
      v-model:visible="deleteVisible"
      header="确认删除连接器"
      :confirm-btn="{ content: '确认删除', theme: 'danger', loading: deleting }"
      @confirm="confirmDelete"
    >
      <p>确定删除连接器「{{ deleteTarget?.name }}」吗？</p>
      <t-checkbox v-model="deleteSourcesFlag">
        同时撤回并删除该连接器已同步的全部知识库文档（含向量与图谱证据）
      </t-checkbox>
    </t-dialog>
  </div>
</template>

<style scoped lang="less">
.connector-manager {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.toolbar-desc {
  flex: 1;
  min-width: 280px;
}
.empty-box {
  padding: 36px 16px;
  text-align: center;
  color: var(--td-text-color-secondary);
}
.connector-list,
.job-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.connector-card,
.job-row {
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-lg, 8px);
  padding: 14px 16px;
  background: var(--td-bg-color-container);
}
.connector-card {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}
.card-main {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 260px;
  flex: 1;
}
.card-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.card-meta {
  display: flex;
  gap: 8px 16px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--td-text-color-secondary);
  code {
    word-break: break-all;
  }
}
.card-error {
  font-size: 12px;
  color: var(--td-error-color);
  overflow-wrap: anywhere;
}
.form-grid-2 {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.form-grid-3 {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.mini-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--td-text-color-secondary);
}
@media (max-width: 560px) {
  .form-grid-2,
  .form-grid-3 {
    grid-template-columns: 1fr;
  }
}
.card-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.job-top {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 13px;
}
.job-time {
  margin-left: auto;
  color: var(--td-text-color-secondary);
  font-size: 12px;
}
</style>
