import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
import { parse, compileScript } from '@vue/compiler-sfc';
import { createRenderer, nextTick } from 'vue';

// Compile the real components and use Vue's renderer with an in-memory host.
// All HTTP requests are intercepted; no server or browser is required.
const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`;
const vueUrl = import.meta.resolve('vue');
const routerStub = moduleUrl('export const onBeforeRouteLeave = fn => globalThis.__knowledgeLeave = fn;');
async function tsModule(path, replacements = {}) {
  let source = await readFile(new URL(path, import.meta.url), 'utf8');
  source = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  for (const [from, to] of Object.entries(replacements)) source = source.replaceAll(`"${from}"`, `"${to}"`);
  return moduleUrl(source);
}
const client = await tsModule('./src/shared/http/client.ts');
const api = await tsModule('./src/modules/knowledge/api.ts', { '@/shared/http/client': client });
async function component(path, replacements) {
  const source = await readFile(new URL(path, import.meta.url), 'utf8');
  const { descriptor, errors } = parse(source, { filename: path });
  assert.deepEqual(errors, []);
  const script = compileScript(descriptor, { id: path, inlineTemplate: true });
  let code = ts.transpileModule(script.content, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  for (const [from, to] of Object.entries({ vue: vueUrl, ...replacements })) code = code.replaceAll(`"${from}"`, `"${to}"`).replaceAll(`'${from}'`, `'${to}'`);
  // Model updates are dispatched explicitly below; DOM-specific directive hooks need no host DOM.
  code = code.replace('vModelText as _vModelText, ', '');
  code = 'const _vModelText = { mounted(el, binding) { el.value = binding.value }, updated(el, binding) { el.value = binding.value } };\n' + code;
  return (await import(moduleUrl(code))).default;
}
const wiki = await component('./src/modules/knowledge/WikiReview.vue', { '@/shared/http/client': client });
// Child component is passed by a registry to avoid serializing its compiled module.
globalThis.__knowledgeWiki = wiki;
const child = moduleUrl('export default globalThis.__knowledgeWiki');
const Knowledge = await component('./src/modules/knowledge/KnowledgeView.vue', { 'vue-router': routerStub, '@/shared/http/client': client, './api': api, './WikiReview.vue': child });

function node(type, text = '') { return { type, text, props: {}, children: [], parent: null }; }
const renderer = createRenderer({
  createElement: type => node(type), createText: text => node('#text', text), createComment: text => node('#comment', text),
  setText: (n, text) => n.text = text, setElementText: (n, text) => { n.text = text; n.children = []; },
  parentNode: n => n.parent, nextSibling: n => n.parent?.children[n.parent.children.indexOf(n) + 1] ?? null,
  insert(n, parent, anchor) { if (n.parent) this.remove(n); n.parent = parent; const i = anchor ? parent.children.indexOf(anchor) : -1; parent.children.splice(i < 0 ? parent.children.length : i, 0, n); },
  remove(n) { if (n.parent) { const i = n.parent.children.indexOf(n); if (i >= 0) n.parent.children.splice(i, 1); n.parent = null; } },
  patchProp(n, key, prev, next) { n.props[key] = next; },
});
const walk = n => [n, ...n.children.flatMap(walk)];
const text = n => n.text + n.children.map(text).join('');
const by = (root, predicate) => { const n = walk(root).find(predicate); assert.ok(n, 'element not found'); return n; };
const button = (root, label) => by(root, n => n.type === 'button' && text(n).includes(label));
const id = (root, value) => by(root, n => n.props.id === value);
const click = n => n.props.onClick?.({ target: n, preventDefault() {} });
const settle = async () => { for (let i = 0; i < 12; i++) { await Promise.resolve(); await nextTick(); } };
const deferred = () => { let resolve; const promise = new Promise(r => resolve = r); return { promise, resolve }; };
const page = { id: 'p1', knowledge_base_id: 'a', slug: 'one', title: 'Page one', page_type: 'article', content: 'original', version: 1, evidence_refs: [] };
const diagnostics = [{ ...page, status: 'valid' }, { id: 'p2', status: 'invalid', title: 'must not be shown' }];
const json = data => new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } });

async function setup(t) {
  const previous = { window: globalThis.window, fetch: globalThis.fetch, localStorage: globalThis.localStorage };
  const listeners = new Map(); let answer = false; const prompts = [];
  globalThis.window = { confirm: message => { prompts.push(message); return answer; }, addEventListener: (name, fn) => listeners.set(name, fn), removeEventListener: (name, fn) => { if (listeners.get(name) === fn) listeners.delete(name); } };
  globalThis.localStorage = { getItem: () => null };
  const pending = { create: null, put: null, listError: false, vectorCalls: [] };
  globalThis.fetch = async (url, options = {}) => {
    if (url === '/api/knowledge-bases' && options.method === 'POST') return pending.create ? pending.create.promise : json({ id: 'c', name: 'new' });
    if (url === '/api/knowledge-bases') return json([{ id: 'a', name: 'A' }, { id: 'b', name: 'B' }, { id: 'c', name: 'C' }]);
    if (url.includes('/sources?')) return json([]);
    if (url.includes('/search?')) { pending.vectorCalls.push(url); return json([{ chunk_id: 'v1', source_id: 's1', filename: 'a.txt', sequence: 0, content: 'vector hit', score: 0.9 }]); }
    if (url.includes('/wiki-pages/p1') && options.method === 'PUT') return pending.put ? pending.put.promise : json({ ...page, title: 'edited' });
    if (url.includes('/wiki-pages/p1')) return json(page);
    if (url.includes('/wiki-pages/diagnostics?')) return json(diagnostics);
    if (url.includes('/wiki-pages?')) return pending.listError ? new Response(JSON.stringify({detail:'invalid evidence'}), {status:409, headers:{'Content-Type':'application/json'}}) : json([page]);
    throw new Error(`Unexpected request: ${url}`);
  };
  const root = node('root'); const app = renderer.createApp(Knowledge); app.mount(root); await settle();
  t.after(() => { app.unmount(); Object.assign(globalThis, previous); delete globalThis.__knowledgeLeave; });
  const select = async value => { const el = id(root, 'knowledge-base'); el.props.onChange({ target: { value } }); await settle(); };
  const edit = async () => { await select('a'); click(button(root, 'Page one')); await settle(); click(button(root, '编辑')); await nextTick(); const input = id(root, 'wiki-title'); input.props['onUpdate:modelValue']('edited'); await nextTick(); };
  return { root, listeners, prompts, pending, select, edit, confirm: value => answer = value };
}

test('vector search requires opt-in and searches the selected knowledge base', async t => {
  const s = await setup(t); await s.select('a');
  id(s.root, 'vector-query').props['onUpdate:modelValue']('hello world');
  const form = by(s.root, n => n.type === 'form' && n.children.some(c => c.props.id === 'vector-query'));
  form.props.onSubmit({ preventDefault() {} }); await settle();
  assert.equal(s.pending.vectorCalls.length, 0);
  const checkbox = by(s.root, n => n.type === 'input' && n.props.type === 'checkbox');
  checkbox.props.onChange({ target: { checked: true } }); await nextTick();
  form.props.onSubmit({ preventDefault() {} }); await settle();
  assert.equal(s.pending.vectorCalls.length, 1);
  assert.ok(s.pending.vectorCalls[0].startsWith('/api/knowledge-bases/a/search?'));
  assert.ok(text(s.root).includes('vector hit'));
});

test('diagnostics identify invalid pages without exposing content', async t => {
  const s = await setup(t); await s.select('a');
  assert.ok(text(s.root).includes('数据诊断')); assert.ok(text(s.root).includes('无效')); assert.ok(text(s.root).includes('p2'));
  assert.ok(!text(s.root).includes('must not be shown'));
});

test('diagnostics remain available when the wiki list rejects invalid evidence', async t => {
  const s = await setup(t); s.pending.listError = true; await s.select('a');
  assert.ok(text(s.root).includes('invalid evidence'));
  assert.ok(text(s.root).includes('p2'));
  assert.ok(!text(s.root).includes('must not be shown'));
});

test('dirty wiki blocks base selection, route leave and unload; confirmation permits discard', async t => {
  const s = await setup(t); await s.edit();
  const target = { value: 'b' }; id(s.root, 'knowledge-base').props.onChange({ target }); await settle();
  assert.equal(target.value, 'a'); assert.equal(id(s.root, 'wiki-title').value, 'edited');
  assert.equal(globalThis.__knowledgeLeave(), false);
  let prevented = false; const event = { preventDefault() { prevented = true; }, returnValue: null }; s.listeners.get('beforeunload')(event);
  assert.equal(prevented, true); assert.equal(event.returnValue, '');
  s.confirm(true); assert.equal(globalThis.__knowledgeLeave(), true); await s.select('b');
  assert.equal(id(s.root, 'knowledge-base').props.value, 'b');
  assert.ok(s.prompts.length >= 3);
});

test('creating a base rechecks dirty state after asynchronous creation', async t => {
  const s = await setup(t); await s.select('a'); s.pending.create = deferred();
  id(s.root, 'new-base').props['onUpdate:modelValue']('new');
  by(s.root, n => n.type === 'form' && n.children.some(c => c.props.id === 'new-base')).props.onSubmit({ preventDefault() {} });
  click(button(s.root, 'Page one')); await settle(); click(button(s.root, '编辑')); await nextTick(); id(s.root, 'wiki-title').props['onUpdate:modelValue']('edited'); await nextTick();
  s.pending.create.resolve(json({ id: 'c', name: 'new' })); await settle();
  assert.equal(id(s.root, 'knowledge-base').props.value, 'a'); assert.equal(id(s.root, 'wiki-title').value, 'edited'); assert.equal(s.prompts.length, 1);
});

test('saving blocks base selection and route leave until save finishes', async t => {
  const s = await setup(t); await s.edit(); s.pending.put = deferred();
  by(s.root, n => n.type === 'form' && n.children.some(c => c.props.id === 'wiki-title')).props.onSubmit({ preventDefault() {} }); await settle();
  const target = { value: 'b' }; id(s.root, 'knowledge-base').props.onChange({ target });
  assert.equal(target.value, 'a'); assert.equal(globalThis.__knowledgeLeave(), false); assert.equal(s.prompts.length, 0);
  let prevented = false; s.listeners.get('beforeunload')({ preventDefault() { prevented = true; }, returnValue: null }); assert.equal(prevented, true);
  s.pending.put.resolve(json({ ...page, title: 'edited' })); await settle();
  assert.equal(globalThis.__knowledgeLeave(), true); await s.select('b'); assert.equal(id(s.root, 'knowledge-base').props.value, 'b');
});
