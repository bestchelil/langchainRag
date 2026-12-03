from collections import Counter

import pymupdf as fitz

from pdf_analysis.scripts import build_structured_bundle as builder
from pdf_analysis.scripts.build_structured_bundle import _page_tables, _page_text


def _table_page(doc, split_underscores=False):
    page = doc.new_page()
    for x in (40, 170):
        for y in (100, 120, 140):
            page.draw_rect((x, y, x + 130, y + 20))
    page.insert_text((50, 114), 'Name')
    page.insert_text((180, 114), 'Description')
    if split_underscores:
        page.insert_text((50, 131), 'rain sensor read()', fontsize=9)
        page.insert_text((50, 137), '_ _', fontsize=9)
    else:
        page.insert_text((50, 134), 'rain_sensor_read()', fontname='tiro')
    page.insert_text((180, 134), 'Same description')
    page.insert_text((50, 154), 'light sensor read()')
    page.insert_text((180, 154), 'Leave prose alone')
    return page


def _extract(page):
    lines = _page_text(page.get_text('dict')['blocks'])
    issues = Counter()
    tables = _page_tables(page, lines, page.get_drawings(), issues)
    return tables, issues


def test_repairs_detached_table_underscores_from_pdf_glyphs():
    with fitz.open() as doc:
        tables, issues = _extract(_table_page(doc))
    assert not issues
    (table, _), = tables
    assert table['header'] == ['Name', 'Description']
    assert [row['cells'] for row in table['rows']] == [
        ['Name', 'Description'],
        ['rain_sensor_read()', 'Same description'],
        ['light sensor read()', 'Leave prose alone'],
    ]


def test_preserves_native_table_text_when_underscores_are_on_a_real_second_line():
    with fitz.open() as doc:
        tables, issues = _extract(_table_page(doc, split_underscores=True))
    assert not issues
    (table, _), = tables
    assert table['rows'][1]['cells'][0] == 'rain sensor read()\n__'


def test_native_character_mismatch_still_rejects_a_table(monkeypatch):
    with fitz.open() as doc:
        page = _table_page(doc)
        table = page.find_tables(strategy='lines_strict', **builder.TABLE_OPTIONS).tables[0]
        extract_native = type(table).extract

        def extract_missing_char(table):
            rows = extract_native(table)
            rows[1][0] = 'rain sensor read()\n_'
            return rows

        monkeypatch.setattr(type(table), 'extract', extract_missing_char)
        tables, issues = _extract(page)
    assert not tables
    assert issues == {'table_candidate_text_not_reconciled': 1}
