"""Check the normalized T06 artifact and ensure unrelated tables are unchanged."""
import json
from collections import Counter
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / 'out'
raw = json.loads((OUT / 'tables.json').read_text(encoding='utf-8'))
fixed = json.loads((OUT / 'tables.normalized.json').read_text(encoding='utf-8'))
old = {t['id']: t for t in raw['tables']}
new = {t['id']: t for t in fixed['tables']}
assert old.keys() == new.keys() and len(new) == len(fixed['tables']) == 17
assert all(old[k] == new[k] for k in old if k != 'T06')
t = new['T06']
rows = t['rows']
assert t['pages'] == [25, 26] and t['continuity']['continuity'] == 'merged'
assert len(rows) == 23 and Counter(r['page'] for r in rows) == {25: 14, 26: 9}
assert [r['row'] for r in rows] == list(range(23))
assert [r['row'] for r in rows if r['cells'] == ['函数', '描述']] == [0]
assert [r['row'] for r in rows if r['col_spans'] == [2]] == [1, 17, 20]
assert [r['cells'] for r in rows[2:14]] == [r['cells'] for r in old['T06']['rows'][2:14]]
assert [r['cells'][0] for r in rows[13:]] == [
    'lv_disp_get_offset_x()', 'lv_disp_get_offset_y()', 'lv_disp_get_antialiasing()',
    'lv_disp_get_dpi()', '屏幕旋转API 函数', 'lv_disp_set_rotation()', 'lv_disp_get_rotation()',
    '其他显示接口API 函数', 'lv_disp_get_next()', 'lv_disp_get_draw_buf',
]
for r in rows:
    fragment = t['bbox_per_page'][r['page'] - 25]
    i = r['row_on_page']
    assert abs(r['y0'] - fragment['row_lines'][i]) < .01
    assert abs(r['y1'] - fragment['row_lines'][i + 1]) < .01
assert t['caption_source']['page'] == 26
assert not any(r['page'] == 26 for r in fixed['pseudo_regions'])
print('PASS: T06 seam, 23 row locations, header, 3 merges, caption and unchanged 16 other tables')
