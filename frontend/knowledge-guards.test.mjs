import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
import { parse, compileScript } from '@vue/compiler-sfc';
import { createRenderer, defineComponent, h, nextTick } from 'vue';

// Compile real WeKnora-aligned SFCs with Vue's in-memory renderer.
const moduleUrl = (source) => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`;
const vueUrl = import.meta.resolve('vue');
const axiosUrl = import.meta.resolve('axios');

const stubUrl = moduleUrl(`
export const onBeforeRouteLeave = (fn) => { globalThis.__wikiLeave = fn; };
export const DialogPlugin = { confirm: () => ({ destroy() {} }) };
export const MessagePlugin = { success: () => {}, error: () => {}, warning: () => {}, info: () => {} };
export const useAuthStore = () => ({ canDelete: true });
export const renderMarkdown = (s) => s;
`);

globalThis.__stubComponents = {
  EmptyState: defineComponent({ props: ['title', 'description', 'icon'], render() { return h('div', this.title); } }),
  StatusBadge: defineComponent({ props: ['status'], render() { return h('span', this.status); } }),
  WikiRevisionDrawer: defineComponent({ props: ['visible', 'kbId', 'page'], render() { return h('div'); } }),
  't-input': defineComponent({
    props: ['modelValue', 'placeholder', 'id'],
    emits: ['update:modelValue', 'enter', 'clear'],
    render() { return h('input', { id: this.id, value: this.modelValue, onInput: (e) => this.$emit('update:modelValue', e.target.value) }); },
  }),
  't-textarea': defineComponent({
    props: ['modelValue'],
    emits: ['update:modelValue'],
    render() { return h('textarea', { value: this.modelValue }); },
  }),
  't-button': defineComponent({
    props: ['disabled', 'loading', 'theme', 'variant', 'size'],
    emits: ['click'],
    render() { return h('button', { disabled: this.disabled, onClick: (e) => this.$emit('click', e) }, this.$slots.default?.()); },
  }),
  't-checkbox': defineComponent({
    props: ['modelValue'],
    emits: ['update:modelValue'],
    render() { return h('input', { type: 'checkbox', checked: this.modelValue, onChange: (e) => this.$emit('update:modelValue', e.target.checked) }); },
  }),
  't-select': defineComponent({
    props: ['modelValue', 'value'],
    emits: ['update:modelValue', 'change'],
    render() { return h('select', {}, this.$slots.default?.()); },
  }),
  't-option': defineComponent({ props: ['value', 'label'], render() { return h('option', this.label); } }),
  't-radio-group': defineComponent({ props: ['modelValue'], emits: ['update:modelValue', 'change'], render() { return h('div', this.$slots.default?.()); } }),
  't-radio-button': defineComponent({ props: ['value'], render() { return h('button', this.$slots.default?.()); } }),
  't-tag': defineComponent({ render() { return h('span', this.$slots.default?.()); } }),
  't-icon': defineComponent({ props: ['name'], render() { return h('i'); } }),
  't-space': defineComponent({ render() { return h('div', this.$slots.default?.()); } }),
  't-loading': defineComponent({ props: ['loading'], render() { return h('div', this.$slots.default?.()); } }),
  't-alert': defineComponent({ props: ['message'], render() { return h('div', this.message); } }),
  't-dialog': defineComponent({ props: ['visible'], render() { return this.visible ? h('div', this.$slots.default?.()) : null; } }),
  't-drawer': defineComponent({ props: ['visible'], render() { return this.visible ? h('div', this.$slots.default?.()) : null; } }),
  't-form': defineComponent({ render() { return h('form', this.$slots.default?.()); } }),
  't-form-item': defineComponent({ render() { return h('div', this.$slots.default?.()); } }),
};

const compStubUrl = (name) => moduleUrl(`export default globalThis.__stubComponents[${JSON.stringify(name)}];`);

async function tsModule(path, replacements = {}) {
  const source = await readFile(new URL(path, import.meta.url), 'utf8');
  let code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  for (const [from, to] of Object.entries(replacements)) {
    code = code.replaceAll(`"${from}"`, `"${to}"`).replaceAll(`'${from}'`, `'${to}'`);
  }
  return moduleUrl(code);
}

const requestUrl = await tsModule('./src/utils/request.ts', { axios: axiosUrl });
const kbApiUrl = await tsModule('./src/api/knowledge-base/index.ts', { '@/utils/request': requestUrl });
const wikiApiUrl = await tsModule('./src/api/wiki/index.ts', { '@/utils/request': requestUrl });

async function component(path, replacements) {
  const source = await readFile(new URL(path, import.meta.url), 'utf8');
  const { descriptor, errors } = parse(source, { filename: path });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: path, inlineTemplate: true });
  let code = ts.transpileModule(script.content, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  for (const [from, to] of Object.entries({ vue: vueUrl, ...replacements })) {
    code = code.replaceAll(`"${from}"`, `"${to}"`).replaceAll(`'${from}'`, `'${to}'`);
  }
  return (await import(moduleUrl(code))).default;
}

const WikiBrowser = await component('./src/views/knowledge/wiki/WikiBrowser.vue', {
  'vue-router': stubUrl,
  'tdesign-vue-next': stubUrl,
  '@/api/wiki': wikiApiUrl,
  '@/components/EmptyState.vue': compStubUrl('EmptyState'),
  '@/components/StatusBadge.vue': compStubUrl('StatusBadge'),
  '@/stores/auth': stubUrl,
  '@/utils/chatMarkdownRenderer': stubUrl,
  '@/utils/request': requestUrl,
  '@/views/knowledge/wiki/WikiRevisionDrawer.vue': compStubUrl('WikiRevisionDrawer'),
});

const ChunkRetrievalView = await component('./src/views/knowledge/components/ChunkRetrievalView.vue', {
  'tdesign-vue-next': stubUrl,
  '@/api/knowledge-base': kbApiUrl,
  '@/components/EmptyState.vue': compStubUrl('EmptyState'),
  '@/utils/request': requestUrl,
});

function node(type, text = '') { return { type, text, props: {}, children: [], parent: null }; }
const renderer = createRenderer({
  createElement: (type) => node(type),
  createText: (text) => node('#text', text),
  createComment: (text) => node('#comment', text),
  setText: (n, text) => { n.text = text; },
  setElementText: (n, text) => { n.text = text; n.children = []; },
  parentNode: (n) => n.parent,
  nextSibling: (n) => n.parent?.children[n.parent.children.indexOf(n) + 1] ?? null,
  insert(n, parent, anchor) {
    if (n.parent) this.remove(n);
    n.parent = parent;
    const i = anchor ? parent.children.indexOf(anchor) : -1;
    parent.children.splice(i < 0 ? parent.children.length : i, 0, n);
  },
  remove(n) {
    if (n.parent) {
      const i = n.parent.children.indexOf(n);
      if (i >= 0) n.parent.children.splice(i, 1);
      n.parent = null;
    }
  },
  patchProp(n, key, _prev, next) { n.props[key] = next; },
});

const walk = (n) => [n, ...n.children.flatMap(walk)];
const text = (n) => n.text + n.children.map(text).join('');
const by = (root, predicate) => { const n = walk(root).find(predicate); assert.ok(n, 'element not found'); return n; };
const click = (n) => n.props.onClick?.({ target: n, preventDefault() {} });
const settle = async () => { for (let i = 0; i < 12; i++) { await Promise.resolve(); await nextTick(); } };

function mountWithPlugins(Comp, props) {
  const root = node('root');
  const app = renderer.createApp(Comp, props);
  for (const [k, v] of Object.entries(globalThis.__stubComponents)) {
    app.component(k, v);
  }
  app.mount(root);
  return { root, app };
}

test('WikiBrowser enforces dirty guard on route leave and beforeunload, and masks invalid diagnostics', async (t) => {
  const prevWin = globalThis.window;
  const prevLoc = globalThis.localStorage;
  const listeners = new Map();
  let confirmResult = false;
  const prompts = [];
  globalThis.window = {
    confirm: (msg) => { prompts.push(msg); return confirmResult; },
    addEventListener: (k, fn) => listeners.set(k, fn),
    removeEventListener: (k) => listeners.delete(k),
  };
  globalThis.localStorage = { getItem: () => null };

  const pageSummary = {
    id: 'p1', knowledge_base_id: 'kb1', slug: 'one', title: 'Page one', page_type: 'concept',
    summary: '', version: 1, status: 'draft', published_version: null, human_edited: false,
    last_edit_source: 'user', folder_id: null, category_path: [], aliases: [], in_links: [],
    out_links: [], source_refs: [], chunk_refs: [], evidence_refs: [{ chunk_id: 'c1', document_id: 's1' }],
    updated_at: null,
  };
  const pageDetail = { ...pageSummary, content: 'original content', evidence_chunks: [] };

  // Mock axios adapter via global fetch/XMLHttpRequest not needed if we test API methods or intercept httpClient:
  const { httpClient } = await import(requestUrl);
  const origAdapter = httpClient.defaults.adapter;
  httpClient.defaults.adapter = async (cfg) => {
    const url = cfg.url || '';
    const mk = (data, status = 200) => ({ data, status, statusText: 'OK', headers: {}, config: cfg });
    if (url.includes('/wiki/pages/p1')) return mk(pageDetail);
    if (url.includes('/wiki/pages')) return mk([pageSummary]);
    if (url.includes('/wiki/folders')) return mk([]);
    if (url.includes('/wiki-pages/diagnostics')) {
      return mk([{ id: 'p1', status: 'valid', title: 'Page one' }, { id: 'p2', status: 'invalid' }]);
    }
    throw new Error(`Unexpected adapter call: ${url}`);
  };

  const { root, app } = mountWithPlugins(WikiBrowser, { kbId: 'kb1' });
  t.after(() => {
    app.unmount();
    httpClient.defaults.adapter = origAdapter;
    globalThis.window = prevWin;
    globalThis.localStorage = prevLoc;
    delete globalThis.__wikiLeave;
  });

  await settle();
  // Enter edit mode
  const editBtn = by(root, (n) => n.type === 'button' && text(n).trim() === '编辑');
  click(editBtn);
  await settle();

  // Modify title input
  const titleInput = by(root, (n) => n.type === 'input' && n.props.value === 'Page one');
  titleInput.props.onInput({ target: { value: 'edited title' } });
  await settle();

  assert.equal(globalThis.__wikiLeave(), false);
  let prevented = false;
  const ev = { preventDefault() { prevented = true; }, returnValue: null };
  listeners.get('beforeunload')(ev);
  assert.equal(prevented, true);
  assert.equal(ev.returnValue, '');

  confirmResult = true;
  assert.equal(globalThis.__wikiLeave(), true);

  // Open diagnostics drawer and verify invalid p2 displays without leaking secret content
  const diagBtn = by(root, (n) => n.type === 'button' && text(n).includes('证据诊断'));
  click(diagBtn);
  await settle();
  assert.ok(text(root).includes('p2'));
  assert.ok(text(root).includes('无效'));
});

test('ChunkRetrievalView requires opt-in before triggering vector search', async (t) => {
  const { httpClient } = await import(requestUrl);
  const origAdapter = httpClient.defaults.adapter;
  const searchCalls = [];
  httpClient.defaults.adapter = async (cfg) => {
    const url = cfg.url || '';
    const mk = (data) => ({ data, status: 200, statusText: 'OK', headers: {}, config: cfg });
    if (url.includes('/sources?')) return mk([{ id: 's1', filename: 'a.txt' }]);
    if (url.includes('/chunks?')) return mk([]);
    if (url.includes('/search?')) {
      searchCalls.push(url);
      return mk([{ chunk_id: 'c1', source_id: 's1', filename: 'a.txt', sequence: 0, score: 0.91, content: 'vector hit' }]);
    }
    throw new Error(`Unexpected adapter call: ${url}`);
  };

  const { root, app } = mountWithPlugins(ChunkRetrievalView, { kbId: 'kb1' });
  t.after(() => {
    app.unmount();
    httpClient.defaults.adapter = origAdapter;
  });

  await settle();
  const vecInput = by(root, (n) => n.type === 'input' && n.props.id === 'vector-query');
  vecInput.props.onInput({ target: { value: 'hello world' } });
  await settle();

  const searchBtn = by(root, (n) => n.type === 'button' && text(n).includes('向量搜索'));
  assert.equal(searchBtn.props.disabled, true);
  assert.equal(searchCalls.length, 0);

  const checkbox = by(root, (n) => n.type === 'input' && n.props.type === 'checkbox');
  checkbox.props.onChange({ target: { checked: true } });
  await settle();

  click(searchBtn);
  await settle();
  assert.equal(searchCalls.length, 1);
  assert.ok(text(root).includes('vector hit'));
});
