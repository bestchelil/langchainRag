"""Repair this document's T06 from PDF geometry; leave the raw export untouched."""
import argparse
import json
from collections import Counter
from pathlib import Path

import pymupdf
from table_extract import DEFAULT_PDF, page_lines, extract_cells, find_caption, page_text_lines

ROOT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def extract_fragment(page, left, right, top, bottom, expected_cols, expected_rows):
    horizontal, vertical, _ = page_lines(page)
    ys = sorted({y for y, a, b in horizontal
                 if top - 1 <= y <= bottom + 1 and a <= left + 2 and b >= right - 2})
    require(len(ys) == expected_rows + 1, f'p{page.number + 1}: unexpected row boundaries: {ys}')
    candidates = [[(x, a, b) for x, a, b in vertical
                   if abs(x - expected) <= 1 and min(b, ys[-1]) > max(a, ys[0])]
                  for expected in expected_cols]
    require(all(len({x for x, _, _ in group}) == 1 for group in candidates),
            f'p{page.number + 1}: missing or ambiguous column boundaries')
    xs = [group[0][0] for group in candidates]
    region = {'row_lines': ys, 'col_lines': xs,
              'col_spans': [[(a, b) for _, a, b in group] for group in candidates],
              'bbox': [left, ys[0], right, ys[-1]]}
    grid, _ = extract_cells(page, region)
    return region, grid


def repair(payload, doc):
    table, = [t for t in payload['tables'] if t['id'] == 'T06']
    require(len(doc) == 31 and table['pages'] in ([25], [25, 26]) and table['n_cols'] == 2,
            'Expected the raw 31-page extract with T06 starting on p25')
    rejected = None
    if table['pages'] == [25]:
        rejected, = [r for r in payload['pseudo_regions'] if r['page'] == 26 and
                     abs(r['bbox'][1] - 79.46) < 1 and abs(r['bbox'][3] - 206.54) < 1]
        continuation = rejected
    else:
        continuation, = [r for r in table['bbox_per_page'] if r['page'] == 26]
    parts, rows, merges = [], [], []
    for page_no, bbox, count in [(25, table['bbox_per_page'][0]['bbox'], 14),
                                 (26, continuation['bbox'], 9)]:
        page = doc[page_no - 1]
        region, grid = extract_fragment(page, bbox[0], bbox[2], bbox[1], bbox[3], table['col_x'], count)
        parts.append({'page': page_no, 'bbox': region['bbox'], 'n_rows': count,
                      'row_lines': region['row_lines'], 'col_lines': region['col_lines']})
        for item in grid:
            row_id = len(rows)
            cells = item['cells']
            span = [c['col_span'] for c in cells]
            role = 'header' if row_id == 0 else 'group' if span == [2] else 'data'
            require(sum(span) == 2 and all(c['text'] for c in cells), f'Invalid T06 row {row_id}: {cells}')
            rows.append({**item, 'row': row_id, 'row_on_page': item['row'], 'page': page_no, 'role': role,
                         'cells': [c['text'] for c in cells], 'col_spans': span, 'cell_sources': cells})
            if role == 'group':
                merges.append({'row': row_id, 'page': page_no, 'col_start': 0, 'col_span': 2})

    delta = round(max(abs(a - b) for a, b in zip(parts[0]['col_lines'], parts[1]['col_lines'])), 2)
    require(delta <= 0.5, 'T06 column boundaries drifted across the seam')
    require([r['row'] for r in rows if r['cells'] == table['header']] == [0], 'T06 header missing or repeated')
    require(Counter(r['role'] for r in rows) == {'header': 1, 'group': 3, 'data': 19}, 'Unexpected row roles')
    require([r['cells'][0] for r in rows[13:15]] == ['lv_disp_get_offset_x()', 'lv_disp_get_offset_y()'],
            'T06 seam does not match the audited API sequence')
    keys = [r['cells'][0] for r in rows if r['role'] == 'data']
    require(len(set(keys)) == len(keys), 'Duplicate function rows in T06')
    # The numbered caption is printed after the continuation.
    lines = page_text_lines(doc[25])
    matching = [(bbox, text) for bbox, text, _, _ in lines
                if ''.join(text.split()).startswith('表2.3.4.1')
                and 0 <= bbox[1] - parts[1]['bbox'][3] < 12]
    require(len(matching) == 1, f'Expected one T06 caption on p26, found {matching}')
    caption_bbox, caption_text = matching[0]
    table.update(caption=caption_text.strip(), caption_type='表题', caption_source={'page': 26, 'bbox': caption_bbox},
                 pages=[25, 26], bbox_per_page=parts, rows=rows, n_rows_total=len(rows),
                 n_data_rows=len(keys), n_group_rows=len(merges), merged_cells=merges, misaligned_words=[],
                 continuity={'cross_page': True, 'pages': [25, 26], 'header_repeated_on_continuation': False,
                             'column_x_delta_max': delta, 'column_widths': table['col_widths'],
                             'junction': {'from_page': 25, 'to_page': 26, 'after_row': 13, 'before_row': 14},
                             'row_cut': False, 'continuity': 'merged',
                             'evidence': ['两页列线对齐；分页处是完整行边界', 'offset_x 后接 offset_y；续页没有重复表头']})
    if rejected is not None:
        payload['pseudo_regions'].remove(rejected)
    payload['cross_page_pairs_checked'] = [
        pair for pair in payload['cross_page_pairs_checked']
        if (pair.get('from_page'), pair.get('to_page')) != (25, 26)
    ]
    payload['cross_page_pairs_checked'].insert(0, {'from_page': 25, 'to_page': 26, 'col_delta': delta,
                                                  'bottom_tight': True, 'top_tight': True,
                                                  'same_columns': True, 'verdict': 'merged'})
    payload['summary'].update(cross_page_tables=1, continuity_counts={'ok': 16, 'merged': 1},
                              pseudo_regions_excluded=len(payload['pseudo_regions']), physical_table_regions=18)
    payload['meta']['postprocessed_by'] = 'pdf_analysis/scripts/repair_t06.py'
    return table


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pdf', type=Path, default=Path(DEFAULT_PDF))
    args = parser.parse_args()
    raw = ROOT / 'out' / 'tables.json'
    target = ROOT / 'out' / 'tables.normalized.json'
    payload = json.loads(raw.read_text(encoding='utf-8'))
    with pymupdf.open(args.pdf) as doc:
        table = repair(payload, doc)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"{table['id']}: p25–26, {table['n_rows_total']} rows, {table['n_data_rows']} data rows, "
          f"{table['n_group_rows']} merged groups, caption={table['caption']}")
    print(target)


if __name__ == '__main__':
    main()
