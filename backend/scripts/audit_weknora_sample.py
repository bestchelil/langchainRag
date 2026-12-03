"""Local PDF/Markdown table audit; no network, OCR or model calls."""
import json
from pathlib import Path

import pymupdf


def main():
    source = Path('D:/Desktop/【正点原子】DNESP32S3开发板/DNESP32S3 V1.0 硬件参考手册.pdf')
    run = Path('D:/Desktop/WeKnora解析验收/e5bc874919d7434cb8e1f410a7ebf706')
    output = run / 'audit'
    output.mkdir(exist_ok=False)
    manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
    raw = (run / 'document.md').read_text(encoding='utf-8')
    records = []
    with pymupdf.open(source) as doc:
        for index, page in enumerate(doc):
            text = page.get_text()
            # Exclude table-of-contents pages by requiring actual row values.
            if not (('IO4' in text and 'LCD_DE' in text) or
                    ('IO0' in text and 'BOOT' in text and 'IO35' in text) or
                    ('硬件资源列表' in text and 'USB' in text and len(text) > 1000)):
                continue
            page_no = index + 1
            (output / f'page-{page_no:02d}.txt').write_text(text, encoding='utf-8')
            page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5)).save(
                output / f'page-{page_no:02d}.png')
            spans = [s for s in manifest['sources']
                     if json.loads(s['locator_json']).get('page') == page_no]
            mapped = '\n'.join(raw[s['start']:s['end']] for s in spans)
            (output / f'page-{page_no:02d}-mapped.md').write_text(mapped, encoding='utf-8')
            records.append({'pdf_page': page_no, 'source_spans': len(spans),
                            'pdf_text_chars': len(text), 'mapped_chars': len(mapped)})
    (output / 'pages.json').write_text(json.dumps(records, indent=2), encoding='utf-8')
    print(json.dumps(records))


if __name__ == '__main__':
    main()
