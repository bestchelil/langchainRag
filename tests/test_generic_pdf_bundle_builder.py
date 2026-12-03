import hashlib
import json

import pymupdf as fitz
import pytest

from backend.app.services.structured_bundle import load_structured_bundle
from pdf_analysis.scripts.build_structured_bundle import build_bundle


def _make_pdf(path):
    with fitz.open() as doc:
        for n in range(3):
            page = doc.new_page(width=420, height=590)
            page.insert_text((20, 22), 'Running title')
            page.insert_text((20, 80), ('1 A section' if n == 0 else 'This section continues'))
            page.draw_rect(fitz.Rect(40, 110, 350, 140), color=None, fill=(.8, .8, .8))
            page.insert_text((45, 122), 'int f(void) {', fontname='cour')
            page.insert_text((45, 134), '  return 1;', fontname='cour')
            for x in (40, 160, 350):
                page.draw_rect(fitz.Rect(x, 170, x + .5, 220), color=None, fill=(0, 0, 0))
            for y in (170, 195, 220):
                page.draw_rect(fitz.Rect(40, y, 350.5, y + .5), color=None, fill=(0, 0, 0))
            for point, cell in [((50, 185), 'Parameter'), ((170, 185), 'Meaning'),
                                ((50, 210), 'hz'), ((170, 210), 'frequency')]:
                page.insert_text(point, cell)
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 10, 10), False)
            pix.clear_with(11)
            page.insert_image(fitz.Rect(60, 260, 110, 310), pixmap=pix)
            page.insert_text((60, 321), 'Figure 1: embedded image')
        doc.set_toc([[1, '1 A section', 1], [2, 'Nonexistent printed heading', 3]])
        doc.save(path)


def test_builds_and_validates_existing_contract(tmp_path):
    pdf = tmp_path / 'source.pdf'
    out = tmp_path / 'bundle'
    _make_pdf(pdf)
    report = build_bundle(pdf, out)
    assert report['page_count'] == report['pages_with_text'] == 3
    assert report['pdf_sha256'] == hashlib.sha256(pdf.read_bytes()).hexdigest()
    assert report['source_nonwhitespace_chars'] == report['exported_nonwhitespace_chars']
    assert report['matched_outline_headings'] == 1
    assert report['element_types'] == {'banner': 3, 'heading': 1, 'paragraph': 2,
                                       'code': 3, 'table_region': 3, 'image': 3, 'caption': 3}
    assert report['unique_images'] == 1
    assert report['code_cross_page_merges'] == report['table_cross_page_merges'] == 0
    blocks = load_structured_bundle(out, preserve_captions=True)
    assert len(blocks) == report['validated_blocks']
    assert all(len(block.sources) == 1 for block in blocks)
    assert [block.metadata['outline_page'] for block in blocks if block.metadata.get('role') == 'heading'] == [1]
    assert all((out / block.metadata['file']).is_file() for block in blocks if block.kind == 'image')
    assert all('Parameter | Meaning' in block.text for block in blocks if block.kind == 'table')
    assert json.loads((out / 'code_continuity.json').read_text(encoding='utf-8')) == []
    with pytest.raises(FileExistsError):
        build_bundle(pdf, out)


def test_reports_blank_pages_but_rejects_entirely_empty_text_layer(tmp_path):
    pdf = tmp_path / 'source.pdf'
    with fitz.open() as doc:
        doc.new_page()
        doc.save(pdf)
    output = tmp_path / 'bundle'
    with pytest.raises(ValueError, match='no extractable text layer'):
        build_bundle(pdf, output)
    assert not output.exists()
    with fitz.open(pdf) as doc:
        doc.new_page().insert_text((72, 72), 'Page two only')
        doc.saveIncr()
    assert build_bundle(pdf, output)['pages_without_text'] == [1]
