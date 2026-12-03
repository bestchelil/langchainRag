<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { onBeforeRouteLeave } from "vue-router";
import { ApiError } from "@/shared/http/client";
import WikiReview from "./WikiReview.vue";

const wikiReview = ref<InstanceType<typeof WikiReview> | null>(null);
import { createKnowledgeBase, uploadSource, uploadPdfSource, listKnowledgeBases, listSources, listChunks, searchLiteral, searchVector, type KnowledgeBase, type Source, type Chunk, type SearchResult } from "./api";

const bases = ref<KnowledgeBase[]>([]);
const selectedBase = ref("");
const sources = ref<Source[]>([]);
const selectedSource = ref("");
const chunks = ref<Chunk[]>([]);
const results = ref<SearchResult[]>([]);
const vectorResults = ref<SearchResult[]>([]);
const query = ref("");
const vectorQuery = ref("");
const searched = ref(false);
const vectorSearched = ref(false);
const vectorEnabled = ref(false);
const loadingBases = ref(false);
const loadingSources = ref(false);
const loadingChunks = ref(false);
const searching = ref(false);
const vectorSearching = ref(false);
const baseError = ref("");
const sourceError = ref("");
const chunkError = ref("");
const searchError = ref("");
const vectorSearchError = ref("");
const sourceOffset = ref(0);
const chunkOffset = ref(0);
const newName = ref("");
const creating = ref(false);
const createError = ref("");
const createSuccess = ref("");
const file = ref<File | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);
const uploading = ref(false);
const uploadError = ref("");
const uploadSuccess = ref("");
const pdfFile = ref<File | null>(null);
const pdfInput = ref<HTMLInputElement | null>(null);
const uploadingPdf = ref(false);
const pdfError = ref("");
const pdfSuccess = ref("");
const pageSize = 50;
let baseVersion = 0, sourceVersion = 0, chunkVersion = 0, searchVersion = 0, vectorVersion = 0;
const message = (err: unknown) => err instanceof ApiError ? err.message : "读取失败，请重试";

async function loadBases() {
  const version = ++baseVersion;
  loadingBases.value = true; baseError.value = "";
  try { const data = await listKnowledgeBases(); if (version === baseVersion) bases.value = data; }
  catch (err) { if (version === baseVersion) baseError.value = message(err); }
  finally { if (version === baseVersion) loadingBases.value = false; }
}
async function createBase() {
  if (wikiReview.value?.saving) return;
  const name = newName.value.trim();
  createError.value = ""; createSuccess.value = "";
  if (!name || name.length > 200) { createError.value = "请输入 1–200 个字符的知识库名称"; return; }
  creating.value = true;
  try {
    const created = await createKnowledgeBase(name);
    newName.value = ""; createSuccess.value = "知识库已创建。";
    await loadBases();
    if (wikiReview.value?.saving || (wikiReview.value?.dirty && !window.confirm("Wiki 存在未保存的修改；是否切换到新知识库并放弃修改？"))) return;
    selectedBase.value = created.id; changeBase();
  } catch (err) { createError.value = message(err); }
  finally { creating.value = false; }
}
function chooseFile(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0] ?? null;
  uploadError.value = ""; uploadSuccess.value = "";
}
async function upload() {
  const selected = file.value, id = selectedBase.value;
  uploadError.value = ""; uploadSuccess.value = "";
  if (!selected) { uploadError.value = "请选择 UTF-8 .txt 文件"; return; }
  if (!selected.name.toLowerCase().endsWith(".txt")) { uploadError.value = "仅支持 .txt 文件"; return; }
  if (selected.size > 2 * 1024 * 1024) { uploadError.value = "文件不能超过 2 MiB"; return; }
  uploading.value = true;
  try {
    try { new TextDecoder("utf-8", { fatal: true }).decode(await selected.arrayBuffer()); }
    catch { uploadError.value = "文件不是有效的 UTF-8 文本，请转换后重试"; return; }
    await uploadSource(id, selected);
    if (selectedBase.value === id) {
      file.value = null; if (fileInput.value) fileInput.value.value = "";
      uploadSuccess.value = "文件已上传。";
      await loadSources();
    }
  } catch (err) { if (selectedBase.value === id) uploadError.value = message(err); }
  finally { uploading.value = false; }
}
function choosePdf(event: Event) {
  pdfFile.value = (event.target as HTMLInputElement).files?.[0] ?? null;
  pdfError.value = ""; pdfSuccess.value = "";
}
async function uploadPdf() {
  const selected = pdfFile.value, id = selectedBase.value;
  pdfError.value = ""; pdfSuccess.value = "";
  if (!selected || !selected.name.toLowerCase().endsWith(".pdf")) { pdfError.value = "请选择 .pdf 文件"; return; }
  uploadingPdf.value = true;
  try {
    await uploadPdfSource(id, selected);
    if (selectedBase.value === id) {
      pdfFile.value = null; if (pdfInput.value) pdfInput.value.value = "";
      pdfSuccess.value = "PDF 已上传。";
      await loadSources();
    }
  } catch (err) {
    if (selectedBase.value === id) pdfError.value = err instanceof ApiError && err.status === 404
      ? "PDF 导入未启用或知识库不存在，请联系管理员确认后端配置。" : message(err);
  } finally { uploadingPdf.value = false; }
}
async function loadSources(offset = 0) {
  const id = selectedBase.value, version = ++sourceVersion;
  if (!id) return;
  loadingSources.value = true; sourceError.value = "";
  try { const data = await listSources(id, offset, pageSize); if (version === sourceVersion) { sources.value = data; sourceOffset.value = offset; } }
  catch (err) { if (version === sourceVersion) sourceError.value = message(err); }
  finally { if (version === sourceVersion) loadingSources.value = false; }
}
async function loadChunks(offset = 0) {
  const id = selectedBase.value, source = selectedSource.value, version = ++chunkVersion;
  if (!id || !source) return;
  loadingChunks.value = true; chunkError.value = "";
  try { const data = await listChunks(id, source, offset, pageSize); if (version === chunkVersion) { chunks.value = data; chunkOffset.value = offset; } }
  catch (err) { if (version === chunkVersion) chunkError.value = message(err); }
  finally { if (version === chunkVersion) loadingChunks.value = false; }
}
function selectBase(event: Event) {
  const select = event.target as HTMLSelectElement;
  if (wikiReview.value?.saving) { select.value = selectedBase.value; return; }
  if (wikiReview.value?.dirty && !window.confirm("Wiki 存在未保存的修改，确定切换知识库并放弃吗？")) { select.value = selectedBase.value; return; }
  selectedBase.value = select.value;
  changeBase();
}
function changeBase() {
  ++sourceVersion; ++chunkVersion; ++searchVersion; ++vectorVersion;
  sources.value = []; selectedSource.value = ""; chunks.value = []; results.value = []; vectorResults.value = [];
  sourceOffset.value = 0; chunkOffset.value = 0; searched.value = false;
  sourceError.value = ""; chunkError.value = ""; searchError.value = ""; vectorSearchError.value = "";
  file.value = null; if (fileInput.value) fileInput.value.value = "";
  uploadError.value = ""; uploadSuccess.value = "";
  pdfFile.value = null; if (pdfInput.value) pdfInput.value.value = "";
  pdfError.value = ""; pdfSuccess.value = "";
  loadingSources.value = false; loadingChunks.value = false; searching.value = false; vectorSearching.value = false; vectorSearched.value = false;
  if (selectedBase.value) void loadSources();
}
function changeSource() {
  ++chunkVersion; chunks.value = []; chunkOffset.value = 0; chunkError.value = ""; loadingChunks.value = false;
  if (selectedSource.value) void loadChunks();
}
async function search() {
  const q = query.value.trim();
  if (!q || !selectedBase.value) { searchError.value = "请输入搜索内容"; return; }
  const version = ++searchVersion;
  searching.value = true; searchError.value = ""; searched.value = false; results.value = [];
  try { const data = await searchLiteral(selectedBase.value, q); if (version === searchVersion) { results.value = data; searched.value = true; } }
  catch (err) { if (version === searchVersion) searchError.value = message(err); }
  finally { if (version === searchVersion) searching.value = false; }
}
async function searchSemantically() {
  if (!vectorEnabled.value || vectorSearching.value) return;
  const q = vectorQuery.value.trim();
  if (!q || !selectedBase.value) { vectorSearchError.value = "请输入搜索内容"; return; }
  const version = ++vectorVersion;
  vectorSearching.value = true; vectorSearchError.value = ""; vectorSearched.value = false; vectorResults.value = [];
  try { const data = await searchVector(selectedBase.value, q); if (version === vectorVersion) { vectorResults.value = data; vectorSearched.value = true; } }
  catch (err) { if (version === vectorVersion) vectorSearchError.value = message(err); }
  finally { if (version === vectorVersion) vectorSearching.value = false; }
}
function warnBeforeUnload(event: BeforeUnloadEvent) {
  if (wikiReview.value?.dirty || wikiReview.value?.saving) {
    event.preventDefault();
    event.returnValue = "";
  }
}
onBeforeRouteLeave(() => {
  if (wikiReview.value?.saving) return false;
  return !wikiReview.value?.dirty || window.confirm("Wiki 存在未保存的修改，确定离开并放弃吗？");
});
onMounted(() => { window.addEventListener("beforeunload", warnBeforeUnload); void loadBases(); });
onBeforeUnmount(() => window.removeEventListener("beforeunload", warnBeforeUnload));
</script>

<template>
  <section aria-labelledby="knowledge-title">
    <header class="head"><div><h1 id="knowledge-title">知识库管理</h1><p>管理员调试视图，与现有文档和向量检索分离。</p></div><button class="btn btn-ghost" :disabled="loadingBases" @click="loadBases">刷新知识库列表</button></header>
    <p class="notice">仅管理员可用的原型：支持 UTF-8 .txt 文件（不超过 2 MiB）；PDF 导入须由后端显式启用，默认关闭。字面搜索仅匹配文本，不是向量检索或 RAG。</p>
    <div class="card panel">
      <h2>创建知识库</h2>
      <form class="search" @submit.prevent="createBase"><label for="new-base">知识库名称</label><input id="new-base" v-model="newName" class="field-input" maxlength="200" required :disabled="creating" /><button class="btn btn-primary" :disabled="creating">{{ creating ? "创建中…" : "创建" }}</button></form>
      <p v-if="createError" role="alert" class="error">{{ createError }}</p><p v-if="createSuccess" role="status">{{ createSuccess }}</p>
    </div>
    <div class="card panel">
      <label for="knowledge-base">选择知识库</label>
      <select id="knowledge-base" :value="selectedBase" class="field-input" @change="selectBase"><option value="">请选择知识库</option><option v-for="base in bases" :key="base.id" :value="base.id">{{ base.name }}（{{ base.id }}）</option></select>
      <p v-if="loadingBases">正在加载知识库…</p><p v-else-if="baseError" role="alert" class="error">{{ baseError }}</p><p v-else-if="!bases.length">暂无知识库。</p>
    </div>
    <template v-if="selectedBase">
      <WikiReview :key="selectedBase" ref="wikiReview" :knowledge-base-id="selectedBase" />
      <div class="card panel">
        <h2>上传文本来源</h2><p>选择一个 UTF-8 编码的 .txt 文件，最大 2 MiB。</p>
        <form class="search" @submit.prevent="upload"><label for="source-file">文本文件</label><input id="source-file" ref="fileInput" type="file" accept=".txt,text/plain" :disabled="uploading" @change="chooseFile" /><button class="btn btn-primary" :disabled="uploading">{{ uploading ? "上传中…" : "上传" }}</button></form>
        <p v-if="uploadError" role="alert" class="error">{{ uploadError }}</p><p v-if="uploadSuccess" role="status">{{ uploadSuccess }}</p>
      </div>
      <div class="card panel">
        <h2>上传 PDF 来源（可选）</h2>
        <p>后端默认关闭此功能，须由管理员配置并启用。仅索引提取的文本：不进行 OCR 或 VLM 处理，图片和定位信息不被索引。文件大小限制由后端配置。</p>
        <form class="search" @submit.prevent="uploadPdf"><label for="pdf-file">PDF 文件</label><input id="pdf-file" ref="pdfInput" type="file" accept=".pdf,application/pdf" :disabled="uploadingPdf" @change="choosePdf" /><button class="btn btn-primary" :disabled="uploadingPdf">{{ uploadingPdf ? "上传中…" : "上传 PDF" }}</button></form>
        <p v-if="pdfError" role="alert" class="error">{{ pdfError }}</p><p v-if="pdfSuccess" role="status">{{ pdfSuccess }}</p>
      </div>
      <div class="card panel">
        <h2>来源</h2><p v-if="loadingSources">正在加载来源…</p><p v-if="sourceError" role="alert" class="error">{{ sourceError }} <button class="btn btn-ghost" @click="loadSources(sourceOffset)">重试</button></p>
        <template v-if="!loadingSources && !sourceError"><p v-if="!sources.length">当前页没有来源。</p><ul v-else class="source-list"><li v-for="source in sources" :key="source.id"><button type="button" class="source" :aria-pressed="selectedSource === source.id" @click="selectedSource = source.id; changeSource()">{{ source.filename }} <small>{{ source.id }}</small></button></li></ul></template>
        <div class="pager"><button class="btn btn-ghost" :disabled="loadingSources || sourceOffset === 0" @click="loadSources(Math.max(0, sourceOffset - pageSize))">上一页</button><span>偏移 {{ sourceOffset }}</span><button class="btn btn-ghost" :disabled="loadingSources || sources.length < pageSize" @click="loadSources(sourceOffset + pageSize)">下一页</button></div>
      </div>
      <div v-if="selectedSource" class="card panel">
        <h2>来源分块</h2><p>来源 ID：{{ selectedSource }}</p><p v-if="loadingChunks">正在加载分块…</p><p v-if="chunkError" role="alert" class="error">{{ chunkError }} <button class="btn btn-ghost" @click="loadChunks(chunkOffset)">重试</button></p>
        <template v-if="!loadingChunks && !chunkError"><p v-if="!chunks.length">当前页没有分块。</p><article v-for="chunk in chunks" :key="chunk.id" class="item"><h3>分块 {{ chunk.sequence }} · {{ chunk.id }}</h3><small>偏移：{{ chunk.start_offset }}–{{ chunk.end_offset }}</small><p class="content">{{ chunk.content }}</p></article></template>
        <div class="pager"><button class="btn btn-ghost" :disabled="loadingChunks || chunkOffset === 0" @click="loadChunks(Math.max(0, chunkOffset - pageSize))">上一页</button><span>偏移 {{ chunkOffset }}</span><button class="btn btn-ghost" :disabled="loadingChunks || chunks.length < pageSize" @click="loadChunks(chunkOffset + pageSize)">下一页</button></div>
      </div>
      <div class="card panel">
        <h2>向量搜索（实验）</h2>
        <p>查询可能发送至外部 embedding 服务并产生费用；须预先建立隔离索引。此功能不是问答，索引一致性尚未保证。</p>
        <label><input :checked="vectorEnabled" type="checkbox" @change="vectorEnabled = ($event.target as HTMLInputElement).checked" /> 我了解查询可能发送至外部服务</label>
        <form class="search" @submit.prevent="searchSemantically"><label for="vector-query">向量搜索文本</label><input id="vector-query" v-model="vectorQuery" class="field-input" type="search" maxlength="200" required /><button class="btn btn-primary" :disabled="!vectorEnabled || vectorSearching">{{ vectorSearching ? "搜索中…" : "向量搜索" }}</button></form>
        <p v-if="vectorSearchError" role="alert" class="error">{{ vectorSearchError }}</p><p v-if="vectorSearched && !vectorResults.length">没有匹配结果。</p><article v-for="result in vectorResults" :key="result.chunk_id" class="item"><h3>{{ result.filename }} · 分块 {{ result.sequence }}</h3><small>来源 ID：{{ result.source_id }} · 分块 ID：{{ result.chunk_id }} · 分数：{{ result.score }}</small><p class="content">{{ result.content }}</p></article>
      </div>
      <div class="card panel">
        <h2>字面搜索（调试）</h2><p>只检索当前知识库，最多返回 50 条。</p><form class="search" @submit.prevent="search"><label for="literal-query">搜索文本</label><input id="literal-query" v-model="query" class="field-input" type="search" maxlength="200" required /><button class="btn btn-primary" :disabled="searching">{{ searching ? "搜索中…" : "搜索" }}</button></form>
        <p v-if="searchError" role="alert" class="error">{{ searchError }}</p><p v-if="searched && !results.length">没有匹配结果。</p><article v-for="result in results" :key="result.chunk_id" class="item"><h3>{{ result.filename }} · 分块 {{ result.sequence }}</h3><small>来源 ID：{{ result.source_id }} · 分块 ID：{{ result.chunk_id }}</small><p class="content">{{ result.content }}</p></article>
      </div>
    </template>
  </section>
</template>

<style scoped>
.head { display:flex; justify-content:space-between; gap:16px; align-items:start; margin-bottom:24px; }.head h1 { font-size:1.5rem; }.head p, .panel > p { color:var(--text-secondary); margin-top:8px; }.notice { padding:16px; background:var(--surface-muted); border-radius:8px; margin-bottom:16px; line-height:1.6; }.panel { padding:24px; margin-bottom:16px; overflow-wrap:anywhere; }.panel h2 { font-size:1.1rem; }.panel label { display:block; font-weight:600; margin-bottom:8px; }.panel select { max-width:600px; }.error { color:var(--danger) !important; }.source-list { list-style:none; padding:0; margin:12px 0; }.source { display:block; width:100%; text-align:left; padding:12px; border:1px solid transparent; background:var(--surface-muted); cursor:pointer; }.source[aria-pressed="true"] { border-color:var(--primary); }.source small { display:block; overflow-wrap:anywhere; }.pager { display:flex; align-items:center; justify-content:center; gap:12px; margin-top:16px; }.item { border-top:1px solid var(--surface-muted); margin-top:16px; padding-top:16px; }.item h3 { font-size:1rem; }.item small { color:var(--text-secondary); }.content { white-space:pre-wrap; line-height:1.7; margin-top:8px; }.search { display:flex; align-items:end; gap:12px; margin:16px 0; flex-wrap:wrap; }.search label { width:100%; margin:0; }.search input { flex:1; min-width:180px; }@media(max-width:640px) { .head { flex-direction:column; }.panel { padding:16px; }.pager { flex-wrap:wrap; } }
</style>
