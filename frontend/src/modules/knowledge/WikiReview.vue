<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ApiError, errorMessage, getStoredToken, setStoredToken } from "@/shared/http/client";

const props = defineProps<{ knowledgeBaseId: string }>();
interface WikiPage {
  id: string; knowledge_base_id: string; slug: string; title: string; page_type: string;
  content: string; version: number; evidence_refs: { document_id: string; chunk_id: string }[];
}
interface WikiDiagnostic {
  id: string;
  status: "valid" | "invalid";
  title?: string;
}
const pages = ref<WikiPage[]>([]);
const diagnostics = ref<WikiDiagnostic[]>([]);
const page = ref<WikiPage | null>(null);
const title = ref("");
const content = ref("");
const offset = ref(0);
const diagnosticOffset = ref(0);
const limit = 50;
const loading = ref(false);
const loadingDiagnostics = ref(false);
const diagnosticsError = ref("");
const loadingDetail = ref(false);
const saving = ref(false);
const listError = ref("");
const detailError = ref("");
const saveError = ref("");
const success = ref("");
const editing = ref(false);
let listVersion = 0, detailVersion = 0, diagnosticVersion = 0;
const dirty = computed(() => editing.value && !!page.value && (title.value !== page.value.title || content.value !== page.value.content));
defineExpose({ dirty, saving });
const basePath = `/knowledge-bases/${encodeURIComponent(props.knowledgeBaseId)}/wiki-pages`;

async function requestWiki(path: string, options: RequestInit = {}): Promise<unknown> {
  const token = getStoredToken();
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      ...options,
      headers: { Accept: "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      signal: AbortSignal.timeout(120_000),
    });
  } catch { throw new ApiError(0, options.method === "PUT" ? "网络连接失败或请求超时；保存可能已完成，请先重新加载确认。" : "网络连接失败或请求超时，请重试"); }
  if (response.status === 401 && token && getStoredToken() === token) setStoredToken(null);
  let data: unknown = null;
  try { data = await response.json(); } catch { /* handled below */ }
  if (!response.ok) throw new ApiError(response.status, errorMessage(data, response.status));
  return data;
}
function asPage(data: unknown): WikiPage {
  if (!data || typeof data !== "object") throw new ApiError(0, "响应不是有效的 Wiki 页面数据");
  const p = data as WikiPage;
  if (typeof p.id !== "string" || typeof p.title !== "string" || typeof p.content !== "string" || typeof p.version !== "number" || !Array.isArray(p.evidence_refs)) throw new ApiError(0, "响应不是有效的 Wiki 页面数据");
  return p;
}
function message(err: unknown) { return err instanceof ApiError ? err.message : "请求失败，请重试"; }
function asDiagnostic(data: unknown): WikiDiagnostic {
  if (!data || typeof data !== "object") throw new ApiError(0, "响应不是有效的 Wiki 诊断数据");
  const item = data as WikiDiagnostic;
  if (typeof item.id !== "string" || (item.status !== "valid" && item.status !== "invalid")) throw new ApiError(0, "响应不是有效的 Wiki 诊断数据");
  return item;
}
async function loadDiagnostics(next = diagnosticOffset.value) {
  const version = ++diagnosticVersion;
  loadingDiagnostics.value = true; diagnosticsError.value = "";
  try {
    const data = await requestWiki(`${basePath}/diagnostics?limit=${limit}&offset=${next}`);
    if (!Array.isArray(data)) throw new ApiError(0, "响应不是有效的 Wiki 诊断列表数据");
    const result = data.map(asDiagnostic);
    if (version === diagnosticVersion) { diagnostics.value = result; diagnosticOffset.value = next; }
  } catch (err) { if (version === diagnosticVersion) diagnosticsError.value = message(err); }
  finally { if (version === diagnosticVersion) loadingDiagnostics.value = false; }
}
function canDiscard() { return !dirty.value || window.confirm("存在未保存的修改，确定放弃吗？"); }
async function loadList(next = offset.value) {
  const version = ++listVersion;
  loading.value = true; listError.value = "";
  void loadDiagnostics();
  try {
    const data = await requestWiki(`${basePath}?limit=${limit}&offset=${next}`);
    if (!Array.isArray(data)) throw new ApiError  (0, "响应不是有效的 Wiki 列表数据");
    const result = data.map(asPage);
    if (version === listVersion) { offset.value = next; pages.value = result; }
  } catch (err) { if (version === listVersion) listError.value = message(err); }
  finally { if (version === listVersion) loading.value = false; }
}
async function openPage(id: string, force = false) {
  if (!force && !canDiscard()) return;
  const version = ++detailVersion;
  loadingDetail.value = true; detailError.value = ""; saveError.value = ""; success.value = "";
  try {
    const result = asPage(await requestWiki(`${basePath}/${encodeURIComponent(id)}`));
    if (version === detailVersion) { page.value = result; title.value = result.title; content.value = result.content; editing.value = false; }
  } catch (err) { if (version === detailVersion) detailError.value = message(err); }
  finally { if (version === detailVersion) loadingDetail.value = false; }
}
function cancelEdit() { if (canDiscard()) { editing.value = false; saveError.value = ""; } }
async function save() {
  const current = page.value;
  if (!current || saving.value) return;
  saveError.value = ""; success.value = "";
  if (!title.value.trim() || title.value.length > 512 || !content.value.trim()) { saveError.value = "标题须为 1–512 个字符，内容不能为空。"; return; }
  saving.value = true;
  try {
    const result = asPage(await requestWiki(`${basePath}/${encodeURIComponent(current.id)}`, { method: "PUT", body: JSON.stringify({ expected_version: current.version, title: title.value, content: content.value }) }));
    page.value = result; title.value = result.title; content.value = result.content; editing.value = false; success.value = "修改已保存。";
    await loadList();
  } catch (err) {
    saveError.value = err instanceof ApiError && err.status === 409 ? `${err.message}。修改尚未保存；请复制当前内容，再重新加载页面检查最新版本或证据。` : message(err);
  } finally { saving.value = false; }
}
onMounted(() => void loadList());
</script>

<template>
  <section class="card panel" aria-labelledby="wiki-review-title">
    <h2 id="wiki-review-title">Wiki 审阅</h2>
    <p>仅供审阅和编辑，不代表已发布。</p>
    <p v-if="loading" role="status">正在加载 Wiki 页面…</p>
    <section class="diagnostics" aria-labelledby="wiki-diagnostics-title">
      <h3 id="wiki-diagnostics-title">数据诊断</h3>
      <p>管理员诊断仅显示状态和标识符，不展示无效条目的内容。</p>
      <p v-if="loadingDiagnostics" role="status">正在加载诊断…</p>
      <p v-if="diagnosticsError" class="error" role="alert">{{ diagnosticsError }} <button type="button" class="btn btn-ghost" :disabled="loadingDiagnostics" @click="loadDiagnostics()">重试</button></p>
      <ul v-if="!loadingDiagnostics && !diagnosticsError" class="diagnostic-list">
        <li v-for="item in diagnostics" :key="item.id" :class="['diagnostic-item', item.status]">
          <span class="diagnostic-status">{{ item.status === 'invalid' ? '无效' : '有效' }}</span>
          <span>标识符：{{ item.id }}</span>
          <span v-if="item.status === 'valid'">可按常规审阅</span>
          <span v-else>内容已隐藏</span>
        </li>
      </ul>
      <div class="pager"><button type="button" class="btn btn-ghost" :disabled="loadingDiagnostics || diagnosticOffset === 0" @click="loadDiagnostics(Math.max(0, diagnosticOffset - limit))">诊断上一页</button><span>偏移 {{ diagnosticOffset }}</span><button type="button" class="btn btn-ghost" :disabled="loadingDiagnostics || diagnostics.length < limit" @click="loadDiagnostics(diagnosticOffset + limit)">诊断下一页</button></div>
    </section>
    <p v-if="listError" class="error" role="alert">{{ listError }} <button type="button" class="btn btn-ghost" :disabled="loading" @click="loadList()">重试</button></p>
    <template v-if="!loading && !listError">
      <p v-if="!pages.length">当前页没有 Wiki 页面。</p>
      <ul v-else class="pages"><li v-for="item in pages" :key="item.id"><button type="button" class="page-button" :aria-pressed="page?.id === item.id" :disabled="saving || loadingDetail" @click="openPage(item.id)">{{ item.title }} <small>{{ item.page_type }} · {{ item.slug }} · 版本 {{ item.version }}</small></button></li></ul>
    </template>
    <div class="pager"><button type="button" class="btn btn-ghost" :disabled="loading || offset === 0" @click="loadList(Math.max(0, offset - limit))">上一页</button><span>偏移 {{ offset }}</span><button type="button" class="btn btn-ghost" :disabled="loading || pages.length < limit" @click="loadList(offset + limit)">下一页</button></div>
    <p v-if="loadingDetail" role="status">正在加载页面…</p>
    <p v-if="detailError" class="error" role="alert">{{ detailError }}</p>
    <article v-if="page" class="detail" :aria-busy="loadingDetail || saving">
      <h3>{{ page.title }}</h3><p>类型：{{ page.page_type }} · 路径：{{ page.slug }} · 版本：{{ page.version }}</p>
      <h4>证据引用</h4><ul><li v-for="(evidence, index) in page.evidence_refs" :key="index">来源 ID：{{ evidence.document_id }}；分块 ID：{{ evidence.chunk_id }}</li></ul>
      <template v-if="!editing"><h4>内容</h4><p class="content">{{ page.content }}</p><button type="button" class="btn btn-primary" :disabled="loadingDetail || saving" @click="editing = true; success = ''">编辑</button></template>
      <form v-else @submit.prevent="save">
        <label for="wiki-title">标题（必填，最多 512 字符）</label><input id="wiki-title" v-model="title" class="field-input" maxlength="512" required :disabled="saving || loadingDetail" />
        <label for="wiki-content">内容（必填）</label><textarea id="wiki-content" v-model="content" class="field-input" rows="14" required :disabled="saving || loadingDetail"></textarea>
        <div class="actions"><button class="btn btn-primary" :disabled="saving || loadingDetail">{{ saving ? "保存中…" : "保存" }}</button><button type="button" class="btn btn-ghost" :disabled="saving || loadingDetail" @click="cancelEdit">取消</button><button type="button" class="btn btn-ghost" :disabled="saving || loadingDetail" @click="openPage(page.id)">重新加载页面</button></div>
      </form>
      <p v-if="saveError" class="error" role="alert">{{ saveError }}</p><p v-if="success" role="status">{{ success }}</p>
    </article>
  </section>
</template>

<style scoped>
.panel { padding:24px; margin-bottom:16px; overflow-wrap:anywhere; }.panel h2 { font-size:1.1rem; }.panel > p { margin-top:8px; }.pages { list-style:none; padding:0; margin:12px 0; }.page-button { display:block; width:100%; text-align:left; padding:12px; min-height:44px; border:1px solid transparent; background:var(--surface-muted); cursor:pointer; }.page-button[aria-pressed="true"] { border-color:var(--primary); }.page-button small { display:block; }.pager, .actions { display:flex; align-items:center; gap:12px; flex-wrap:wrap; margin-top:16px; }.pager { justify-content:center; }.diagnostics { border:1px solid var(--surface-muted); margin-top:16px; padding:12px; }.diagnostics h3 { margin:0; }.diagnostic-list { list-style:none; padding:0; margin:12px 0 0; }.diagnostic-item { display:flex; gap:10px; flex-wrap:wrap; padding:8px; border-top:1px solid var(--surface-muted); }.diagnostic-status { font-weight:700; }.diagnostic-item.invalid .diagnostic-status { color:var(--danger); }.detail { border-top:1px solid var(--surface-muted); margin-top:16px; padding-top:16px; }.detail h4 { margin-top:16px; }.content { white-space:pre-wrap; line-height:1.7; }.error { color:var(--danger); }.detail label { display:block; font-weight:600; margin:16px 0 8px; }.detail textarea { display:block; width:100%; resize:vertical; }.page-button:focus-visible { outline:2px solid var(--primary); outline-offset:2px; } @media(max-width:640px) { .panel { padding:16px; } }
</style>
