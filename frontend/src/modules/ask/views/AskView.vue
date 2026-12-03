<script setup lang="ts">
import { ref } from "vue";

import { askQuestion } from "@/modules/ask/api";
import { ApiError } from "@/shared/http/client";
import SourceLocation from "@/shared/components/SourceLocation.vue";
import StatusBadge from "@/shared/components/StatusBadge.vue";
import { renderMarkdown } from "@/shared/markdown";
import { relationExpansion } from "@/shared/sourceMetadata";
import type { AskContextBlock, AskResponse, AskSource } from "@/shared/types/api";

interface Turn {
  role: "user" | "assistant";
  /** user：提问原文；assistant：LLM 生成的回答 */
  content: string;
  sources: AskSource[];
  contextBlocks: AskContextBlock[];
  relatedBlocks: { block: AskContextBlock; relation: NonNullable<ReturnType<typeof relationExpansion>> }[];
  contextChars: number;
  budgetChars: number;
  status?: AskResponse["status"] | "failed";
  errorCode?: string | null;
  /** status == "clarification" 时门控返回的候选方向，点选其一再次提问。 */
  clarifications: string[];
  gateReason?: string | null;
}

const QUESTION_MAX_LENGTH = 2000;
const question = ref("");
const responseStates = {
  generated: { label: "已生成（generated）", kind: "success" as const },
  retrieval_only: { label: "仅检索（retrieval_only）", kind: "warning" as const },
  clarification: { label: "需澄清（clarification）", kind: "warning" as const },
  failed: { label: "失败（failed）", kind: "danger" as const },
};
const turns = ref<Turn[]>([]);
const loading = ref(false);
const error = ref("");
let lastQuestion = "";

async function ask(text: string, isRetry = false) {
  if (loading.value) return;
  if (Array.from(text).length > QUESTION_MAX_LENGTH) {
    error.value = `问题不能超过 ${QUESTION_MAX_LENGTH} 个字符`; return;
  }
  if (!isRetry) {
    turns.value.push({
      role: "user",
      content: text,
      sources: [],
      contextBlocks: [],
      relatedBlocks: [],
      contextChars: 0,
      budgetChars: 0,
      clarifications: [],
    });
  }
  loading.value = true;
  error.value = "";
  try {
    const result = await askQuestion({ question: text });
    const clarifications = Array.isArray(result.clarifications) ? result.clarifications : [];
    // 结构变化容错：answer 缺失/为空时给可读提示，不静默失败
    const rawAnswer =
      typeof result.answer === "string" && result.answer.trim()
        ? result.answer
        : "（响应中缺少 answer 字段或为空，请检查后端 /api/ask 返回结构）";
    // 澄清态：answer 是「引导语 + 编号列表」，编号列表由下方可点击按钮呈现，bubble 只保留引导语首行。
    const answer =
      result.status === "clarification" && clarifications.length
        ? rawAnswer.split("\n")[0]
        : rawAnswer;
    const contextBlocks: AskContextBlock[] = [];
    const relatedBlocks: Turn["relatedBlocks"] = [];
    if (Array.isArray(result.context_blocks)) {
      for (const block of result.context_blocks) {
        const relation = relationExpansion(block.source_metadata);
        if (relation) relatedBlocks.push({ block, relation });
        else contextBlocks.push(block);
      }
    }
    turns.value.push({
      role: "assistant",
      content: answer,
      sources: Array.isArray(result.sources) ? result.sources : [],
      contextBlocks,
      relatedBlocks,
      contextChars: typeof result.context_chars === "number" ? result.context_chars : 0,
      budgetChars: typeof result.budget_chars === "number" ? result.budget_chars : 0,
      status: result.status ?? "failed",
      errorCode: result.error_code ?? null,
      clarifications,
      gateReason: result.gate_reason ?? null,
    });
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : "问答失败，请稍后重试";
  } finally {
    loading.value = false;
  }
}

function submit() {
  const text = question.value.trim();
  if (!text || loading.value) return;
  if (Array.from(text).length > QUESTION_MAX_LENGTH) {
    error.value = `问题不能超过 ${QUESTION_MAX_LENGTH} 个字符`; return;
  }
  lastQuestion = text;
  question.value = "";
  void ask(text);
}

function retry() {
  if (lastQuestion) void ask(lastQuestion, true);
}

/** 澄清态：用户点选候选方向后，携带该方向再次提问（走完整检索+生成）。 */
function chooseClarification(option: string) {
  if (loading.value) return;
  void ask(option);
}

function clearChat() {
  turns.value = [];
  error.value = "";
  lastQuestion = "";
}
</script>

<template>
  <section aria-labelledby="ask-title">
    <div class="head">
      <div>
        <h1 id="ask-title">智能问答</h1>
        <p>向量（语义）+ BM25（字面）双路召回 → RRF 融合 → 展开父块 → LLM 生成带出处回答。</p>
      </div>
      <button class="btn btn-ghost" type="button" :disabled="loading" @click="clearChat">清空对话</button>
    </div>

    <div class="chat card" aria-live="polite">
      <div v-if="turns.length === 0 && !loading && !error" class="empty">
        <h2>输入问题</h2>
        <p>例如：粤港澳大湾区数据特区到 2027 年底要打造多少个数据跨境重点场景？回答会标注出处，可对应下方父块/子块核对。</p>
      </div>

      <article v-for="(turn, i) in turns" :key="i" :class="['turn', turn.role]">
        <div v-if="turn.role === 'assistant'" class="response-state">
          <StatusBadge :status="turn.status ?? 'failed'" :overrides="responseStates" />
          <span v-if="turn.errorCode">安全错误码：{{ turn.errorCode }}</span>
          <p v-if="turn.status === 'retrieval_only'">生成暂不可用，以下仅供核对检索内容。</p>
        </div>
        <p v-if="turn.role === 'user'" class="bubble">{{ turn.content }}</p>
        <!-- 助手回答按 Markdown 渲染；先转义后套格式，无 XSS 风险 -->
        <div v-else class="bubble markdown" v-html="renderMarkdown(turn.content)"></div>

        <!-- 澄清态：候选方向，点选其一携带该方向再次提问 -->
        <section
          v-if="turn.role === 'assistant' && turn.status === 'clarification' && turn.clarifications.length"
          class="clarifications"
          aria-label="候选方向"
        >
          <h3 class="blocks-title">请选择你想了解的方向（{{ turn.clarifications.length }}）</h3>
          <div class="clarify-options">
            <button
              v-for="(opt, j) in turn.clarifications"
              :key="j"
              type="button"
              class="clarify-option"
              :disabled="loading"
              @click="chooseClarification(opt)"
            >
              <span class="clarify-index">{{ j + 1 }}</span>
              <span>{{ opt }}</span>
            </button>
          </div>
        </section>

        <template v-if="turn.role === 'assistant'">
          <!-- 命中的父块信息（默认折叠，不把答案挤出屏幕） -->
          <details class="blocks" aria-label="命中父块">
            <summary class="blocks-title">
              <span>命中父块（{{ turn.contextBlocks.length }}）</span>
              <span class="blocks-meta">合并上下文 {{ turn.contextChars }}/{{ turn.budgetChars }} 字符</span>
            </summary>
            <p v-if="turn.contextBlocks.length === 0" class="empty-hint">无匹配父块</p>
            <div v-for="(block, j) in turn.contextBlocks" :key="j" class="block-card">
              <header>
                <strong>{{ block.filename ?? "关联文档已删除" }} · 父块 #{{ block.parent_seq + 1 }}</strong>
                <span class="meta">
                  <span v-if="block.topic" class="tag">{{ block.topic }}</span>
                  <span v-if="block.truncated" class="tag warn">已截断</span>
                  <span>命中子块 {{ block.hit_child_seqs.length ? block.hit_child_seqs.map((n) => n + 1).join("、") : "—" }}</span>
                </span>
              </header>
              <SourceLocation :location="block" />
              <p>{{ block.content }}</p>
            </div>
          </details>

          <details v-if="turn.relatedBlocks.length" class="blocks" aria-label="关系补充上下文">
            <summary class="blocks-title">关系补充上下文（{{ turn.relatedBlocks.length }}）</summary>
            <div v-for="({ block, relation }, j) in turn.relatedBlocks" :key="j" class="block-card">
              <header>
                <strong>{{ block.filename ?? "关联文档已删除" }} · 相关子块 #{{ relation.relatedChildSeq + 1 }}</strong>
                <span class="meta">由命中子块 #{{ relation.hitChildSeq + 1 }} 引入<span v-if="relation.edge"> · {{ relation.edge.kind }}</span></span>
              </header>
              <p v-if="relation.edge?.evidence">关系依据：{{ relation.edge.evidence }}</p>
              <SourceLocation :location="block" />
              <p>{{ block.content }}</p>
            </div>
          </details>

          <!-- 命中的子块信息（默认折叠，作为引用出处按需展开） -->
          <details class="blocks" aria-label="命中子块">
            <summary class="blocks-title">命中子块（{{ turn.sources.length }}）· 引用出处</summary>
            <p v-if="turn.sources.length === 0" class="empty-hint">无匹配子块</p>
            <ul v-else class="sources">
              <li v-for="(source, j) in turn.sources" :key="j">
                <header>
                  <strong>{{ source.filename ?? "关联文档已删除" }}</strong>
                  <span class="meta">
                    <span class="rank">#{{ source.rank }}</span>
                    <span>RRF {{ source.rrf_score.toFixed(4) }}</span>
                    <span v-if="source.dense_score != null">向量 {{ source.dense_score.toFixed(3) }}</span>
                    <span v-if="source.sparse_score != null">BM25 {{ source.sparse_score.toFixed(2) }}</span>
                  </span>
                </header>
                <p class="loc">父块 #{{ source.parent_seq + 1 }} · 子块 #{{ source.seq + 1 }}</p>
                <SourceLocation :location="source" />
                <p>{{ source.content }}</p>
              </li>
            </ul>
          </details>
        </template>
      </article>

      <p v-if="loading" class="thinking"><span class="spinner"></span> 正在检索并生成回答…</p>
      <div v-if="error" class="error" role="alert"><StatusBadge status="failed" :overrides="responseStates" /><p>{{ error }}</p><button v-if="lastQuestion" class="btn btn-ghost" :disabled="loading" @click="retry">重试</button></div>
    </div>

    <form class="composer" @submit.prevent="submit">
      <textarea
        v-model="question"
        class="field-input"
        rows="2"
        placeholder="输入问题，回车发送（Shift+Enter 换行）"
        :disabled="loading"
        @keydown.enter.exact.prevent="submit"
      ></textarea>
      <button class="btn btn-primary" type="submit" :disabled="loading || !question.trim()">提问</button>
    </form>
    <p class="question-limit">{{ Array.from(question.trim()).length }} / {{ QUESTION_MAX_LENGTH }} 字符</p>
  </section>
</template>

<style scoped>
.response-state { margin-bottom: 8px; font-size: .8125rem; color: var(--text-secondary); }
.response-state > span { margin-right: 8px; }
.response-state p { margin-top: 6px; }
.question-limit { margin-top: 6px; color: var(--text-muted); text-align: right; font-size: .75rem; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 28px; }.head h1 { font-size: 1.5rem; }.head p { margin-top: 6px; color: var(--text-secondary); font-size: .875rem; }
.chat { display: flex; flex-direction: column; gap: 16px; min-height: 360px; padding: 24px; }
.empty { padding: 64px 24px; text-align: center; }.empty p { margin-top: 8px; color: var(--text-secondary); }
.turn { display: flex; flex-direction: column; max-width: 82%; }
.turn.user { align-self: flex-end; }.turn.assistant { align-self: flex-start; }
.bubble { padding: 12px 16px; border-radius: 10px; line-height: 1.8; }
.turn.user .bubble { background: var(--primary); color: #fff; border-bottom-right-radius: 4px; white-space: pre-wrap; overflow-wrap: anywhere; }
.turn.assistant .bubble { background: var(--surface-muted); color: var(--text); border-bottom-left-radius: 4px; overflow-wrap: anywhere; }

/* 助手回答的 Markdown 内容 */
.markdown > :first-child { margin-top: 0; }
.markdown > :last-child { margin-bottom: 0; }
.markdown h1, .markdown h2, .markdown h3, .markdown h4, .markdown h5, .markdown h6 { margin: .9em 0 .4em; font-weight: 600; line-height: 1.4; }
.markdown h1 { font-size: 1.25rem; }.markdown h2 { font-size: 1.15rem; }.markdown h3 { font-size: 1.05rem; }.markdown h4, .markdown h5, .markdown h6 { font-size: .95rem; }
.markdown p { margin: .5em 0; }
.markdown ul, .markdown ol { margin: .5em 0; padding-inline-start: 1.6em; }
.markdown li { margin: .2em 0; }
.markdown li > ul, .markdown li > ol { margin: .2em 0; }
.markdown strong { font-weight: 600; }
.markdown em { font-style: italic; }
.markdown code { padding: 1px 5px; border-radius: 4px; background: var(--surface); font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace; font-size: .85em; }
.markdown pre { margin: .6em 0; padding: 10px 12px; border-radius: 8px; background: var(--surface); overflow-x: auto; }
.markdown pre code { padding: 0; background: none; font-size: .8125rem; line-height: 1.6; }
.markdown blockquote { margin: .6em 0; padding: 2px 12px; border-left: 3px solid var(--border); color: var(--text-secondary); }
.markdown hr { margin: .8em 0; border: 0; border-top: 1px solid var(--border); }
.markdown a { color: var(--primary); text-decoration: underline; }
.markdown table { margin: .6em 0; border-collapse: collapse; font-size: .8125rem; }
.markdown th, .markdown td { padding: 6px 10px; border: 1px solid var(--border); text-align: left; }
.markdown th { background: var(--surface-muted); font-weight: 600; }
.clarifications { margin-top: 12px; display: grid; gap: 8px; }
.clarify-options { display: grid; gap: 8px; }
.clarify-option {
  display: flex; align-items: flex-start; gap: 10px; text-align: left;
  padding: 10px 14px; border: 1px solid var(--border); border-radius: var(--radius-sm);
  background: var(--surface); color: var(--text); font-size: .875rem; line-height: 1.6;
  cursor: pointer; transition: border-color .15s, background .15s;
}
.clarify-option:hover:not(:disabled) { border-color: var(--primary); background: var(--surface-muted); }
.clarify-option:disabled { cursor: not-allowed; opacity: .6; }
.clarify-index {
  flex: none; width: 22px; height: 22px; display: inline-flex; align-items: center; justify-content: center;
  border-radius: 999px; background: var(--primary); color: #fff; font-size: .75rem; font-weight: 600;
}
.blocks { margin-top: 12px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); }
.blocks > summary { list-style: none; cursor: pointer; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 9px 12px; font-size: .8125rem; font-weight: 600; color: var(--text-secondary); user-select: none; }
.blocks > summary::-webkit-details-marker { display: none; }
.blocks > summary::before { content: "▸"; color: var(--text-muted); transition: transform .15s; }
.blocks[open] > summary { border-bottom: 1px solid var(--border); }
.blocks[open] > summary::before { transform: rotate(90deg); }
.blocks-meta { font-weight: 400; color: var(--text-muted); }
.empty-hint { margin: 0; padding: 10px 14px; color: var(--text-muted); font-size: .8125rem; }
.block-card { padding: 10px 14px; }
.block-card + .block-card { border-top: 1px solid var(--border); }
.block-card header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.block-card strong { font-size: .875rem; }
.block-card .meta { color: var(--text-muted); font-size: .75rem; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.block-card p { margin-top: 6px; color: var(--text-secondary); font-size: .8125rem; line-height: 1.7; white-space: pre-wrap; }
.tag { padding: 1px 8px; border-radius: 999px; background: var(--surface-muted); color: var(--text-secondary); font-size: .75rem; }
.tag.warn { color: var(--danger); }
.sources { margin: 0; list-style: none; }
.sources li { padding: 10px 14px; }
.sources li + li { border-top: 1px solid var(--border); }
.sources header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.sources strong { font-size: .875rem; }
.sources .meta { color: var(--text-muted); font-size: .75rem; font-variant-numeric: tabular-nums; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sources .meta .rank { padding: 0 7px; border-radius: 999px; background: var(--surface-muted); color: var(--text); font-weight: 600; }
.sources .loc { margin-top: 2px; color: var(--text-muted); font-size: .75rem; }
.sources li > p { margin-top: 6px; color: var(--text-secondary); font-size: .8125rem; line-height: 1.6; }
.thinking { display: flex; align-items: center; gap: 8px; color: var(--text-secondary); font-size: .875rem; }
.error { padding: 16px; border-radius: var(--radius-sm); background: var(--surface-muted); color: var(--danger); font-size: .875rem; }.error .btn { margin-top: 12px; }
.composer { display: flex; align-items: flex-end; gap: 12px; margin-top: 20px; }
.composer textarea { flex: 1; resize: vertical; min-height: 56px; }
@media (max-width: 640px) { .head { align-items: flex-start; }.head p { max-width: 240px; }.turn { max-width: 100%; }.chat { padding: 16px; }.composer { align-items: stretch; flex-direction: column; }.composer .btn { width: 100%; } }
</style>
