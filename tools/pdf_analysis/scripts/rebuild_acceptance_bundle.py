"""Rebuild the LVGL-specific acceptance bundle from the original PDF."""
import hashlib
import json
from pathlib import Path

import pymupdf

import extract
import table_extract
from repair_t06 import repair


def main():
    out = Path('pdf_analysis/acceptance/bundle').resolve()
    pdf = extract.PDF
    with pdf.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    extract.OUT = out
    extract.IMG_DIR = out / 'images'
    extract.main()
    table_extract.main(['--pdf', str(pdf), '--out-dir', str(out), '--skip-find-tables'])
    payload = json.loads((out / 'tables.json').read_text(encoding='utf-8'))
    with pymupdf.open(pdf) as doc:
        repair(payload, doc)
    (out / 'tables.normalized.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    path = out / 'elements.json'
    elements = json.loads(path.read_text(encoding='utf-8'))
    with pdf.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != digest:
            raise RuntimeError('PDF changed during extraction')
    elements['pdf_sha256'] = digest
    path.write_text(json.dumps(elements, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
