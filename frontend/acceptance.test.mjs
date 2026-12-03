import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';

const axiosUrl = import.meta.resolve('axios');

async function loadTypeScript(path, replacements = {}) {
  let source = await readFile(new URL(path, import.meta.url), 'utf8');
  let { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });
  for (const [from, to] of Object.entries(replacements)) {
    outputText = outputText.replaceAll(`"${from}"`, `"${to}"`).replaceAll(`'${from}'`, `'${to}'`);
  }
  return import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
}

const { validateUploadFiles } = await loadTypeScript('./src/utils/validation.ts');
const client = await loadTypeScript('./src/utils/request.ts', { axios: axiosUrl });
const { structuredSource, relationExpansion } = await loadTypeScript('./src/utils/sourceMetadata.ts');
const capabilities = {
  max_upload_size_mb: 50,
  max_upload_size_bytes: 50 * 1024 ** 2,
  max_batch_files: 20,
  allowed_extensions: ['.pdf', '.docx', '.txt'],
};

test('upload accepts 23.46MiB and exact limit, rejects limit plus one byte', () => {
  assert.equal(validateUploadFiles([{ name: 'idf.pdf', size: 24597498 }], capabilities), '');
  assert.equal(validateUploadFiles([{ name: 'limit.PDF', size: capabilities.max_upload_size_bytes }], capabilities), '');
  assert.match(validateUploadFiles([{ name: 'large.pdf', size: capabilities.max_upload_size_bytes + 1 }], capabilities), /50 MiB/);
});

test('upload permits 20 files, rejects 21, ignores unreliable browser MIME', () => {
  const files = Array.from({ length: 20 }, () => ({ name: 'manual.pdf', size: 20, type: 'application/octet-stream' }));
  assert.equal(validateUploadFiles(files, capabilities), '');
  assert.match(validateUploadFiles([...files, files[0]], capabilities), /20/);
  assert.match(validateUploadFiles([{ name: 'payload.exe', size: 1 }], capabilities), /仅支持/);
});

test('后端 422 信封（data 数组）展示字段级错误且不回显 input', () => {
  const message = client.errorMessage(
    { code: 422, message: '请求参数校验失败', data: [{ loc: ['body', 'question'], msg: 'String too long', input: 'secret' }] },
    422,
  );
  assert.equal(message, 'question：String too long');
  assert.doesNotMatch(message, /secret|object Object/);
});

test('兼容默认 FastAPI 的 422 detail 数组形态', () => {
  const message = client.errorMessage(
    { detail: [{ loc: ['body', 'question'], msg: 'String too long', input: 'secret' }] },
    422,
  );
  assert.equal(message, 'question：String too long');
  assert.doesNotMatch(message, /secret|object Object/);
});

test('后端 HTTP 异常信封（message 字段）直接透出错误文本', () => {
  const message = client.errorMessage({ code: 401, message: '无效或过期的凭据', data: null }, 401);
  assert.equal(message, '无效或过期的凭据');
});

test('401 clears session before parsing body and network errors are readable', async () => {
  let stored = 'expired-token';
  let events = 0;
  globalThis.localStorage = {
    getItem: () => stored,
    setItem: (_, value) => { stored = value; },
    removeItem: () => { stored = null; },
  };
  globalThis.window = { dispatchEvent: () => { events++; } };
  globalThis.fetch = async () => new Response('not-json', { status: 401 });
  await assert.rejects(client.request('/documents'), (error) => error.status === 401);
  assert.equal(stored, null);
  assert.equal(events, 1);
  globalThis.fetch = async () => { throw new TypeError('offline'); };
  await assert.rejects(client.request('/documents'), /网络连接失败/);
});

test('structured-v2 reads multiple pages, table row geometry and real edge arrays', () => {
  const source = structuredSource({
    rule_version: 'structured-v2',
    title_path: ['2 API', '2.3 Display'],
    strategy: 'table_rows',
    pages: [26, 25, 26, '27'],
    parent_pages: [24, 25, 26],
    atom_id: 'table',
    source_locations: [{ page: 25, bbox: [0, 1, 2, 3] }, { page: 26, bbox: null }],
    row_bboxes: [
      { page: 26, row: 0, bbox: [1, 4, 8, 5], cell_sources: [] },
      { page: 26, row: 1, bbox: null, cell_sources: [{ bbox: [1, 5, 2, 6] }] },
    ],
    relations: [{ source_id: 'reference', target_id: 'table', kind: 'back_ref_to', evidence: { text: '上表' } }],
  });
  assert.deepEqual(source.pages, [25, 26]);
  assert.deepEqual(source.titlePath, ['2 API', '2.3 Display']);
  assert.deepEqual(source.locations, [{ page: 25, bbox: '0, 1, 2, 3' }, { page: 26, bbox: '' }]);
  assert.deepEqual(source.rows, [
    { page: 26, index: 0, bounds: '1, 4, 8, 5', cells: [] },
    { page: 26, index: 1, bounds: '', cells: ['1, 5, 2, 6'] },
  ]);
  assert.deepEqual(source.relations, [{ kind: 'back_ref_to', source: 'reference', target: 'table', evidence: '上表' }]);
});

test('relation expansion uses server zero-based child sequences, independent of block truncation', () => {
  const edge = { source_id: 'reference', target_id: 'table', kind: 'back_ref_to', evidence: { text: '上表' } };
  const metadata = { rule_version: 'structured-v2', relation_expansion: { hit_child_seq: 0, related_child_seq: 8, edge } };
  assert.deepEqual(relationExpansion(metadata), {
    hitChildSeq: 0,
    relatedChildSeq: 8,
    edge: { source: 'reference', target: 'table', kind: 'back_ref_to', evidence: '上表' },
  });
  assert.equal(relationExpansion({ rule_version: 'structured-v2', relations: [edge] }), null);
  assert.equal(relationExpansion({ relation_expansion: metadata.relation_expansion }), null);
  assert.equal(relationExpansion({ rule_version: 'structured-v2', relation_expansion: { hit_child_seq: 0 } }), null);
});

test('legacy or absent metadata preserves scalar fallback; partial v2 metadata is safe', () => {
  assert.equal(structuredSource(null), null);
  assert.equal(structuredSource({ pages: [4], strategy: 'legacy' }), null);
  const partial = structuredSource({
    rule_version: 'structured-v2',
    pages: [null, 0],
    source_locations: [{ page: 7, bbox: ['1', 2, 3, 4] }],
    relations: { group_id: 'old-design' },
    line_range: [3, 4],
  });
  assert.deepEqual(partial.pages, [7]);
  assert.deepEqual(partial.locations, [{ page: 7, bbox: '' }]);
  assert.deepEqual(partial.lineRange, [3, 4]);
  assert.deepEqual(partial.relations, []);
});
