"""Evaluate online LVGL recall through real hybrid retrieval, without generation."""
import argparse
import json
import time
from collections import Counter
from pathlib import Path

from sqlalchemy import select

from backend.app.services.retrieval_service import hybrid_retrieve
from backend.db.models import DocumentStatus, TechnicalDocument
from backend.db.session import get_session_factory
from backend.scripts.eval_chunk_v2 import PROBES, _normalized

QUESTIONS = (
    'LVGL 移植教程推荐从哪个 GitHub 地址下载源码？',
    '图1.1.2 展示了什么？',
    'LVGL 的 examples 文件夹有哪些内容？请参考表1.1.2。',
    'LVGL 用于移植的实例放在哪个目录？',
    'RGB 屏是如何初始化的？查找 lv_port_disp_init 的实现。',
    '移植教程中在哪里调用 lv_disp_drv_register 注册显示驱动？',
    '触摸屏输入回调 touchpad_read 如何读取坐标？',
    '触控移植的跨页示例中有哪些 #include 声明？',
    '显示驱动的 sw_rotate 标志怎样设置？',
    '图2.3.3.1 是哪一张旋转示意图？',
    'lv_disp_get_offset_x 在显示 API 表里是做什么的？',
    'lv_disp_get_offset_y 在显示 API 表里是做什么的？',
    '图1.5.1 展示音乐 Demo 要启用哪些字体？',
    'lv_tick_elaps 的参数和实现是什么？',
)
KINDS = {'prose': {'prose', 'text', 'listitem'}, 'figure': {'figure', 'image', 'caption'}}


def matches(item, doc_id, kind, page, needle):
    return (item['document_id'] == doc_id and item.get('block_type') in KINDS.get(kind, {kind})
            and page in (item.get('source_metadata') or {}).get('pages', [])
            and _normalized(needle) in _normalized(item.get('content') or ''))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--document-id', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    rows = []
    totals = Counter()
    with get_session_factory()() as session:
        doc = session.scalar(select(TechnicalDocument).where(
            TechnicalDocument.id == args.document_id, TechnicalDocument.deleted_at.is_(None),
            TechnicalDocument.status == DocumentStatus.ready))
        if not doc:
            parser.error('expected document is not ready')
        for (name, kind, page, needle), question in zip(PROBES, QUESTIONS, strict=True):
            start = time.perf_counter()
            result = hybrid_retrieve(session, question, top_k=10)
            rank = next((i for i, item in enumerate(result.sources, 1)
                         if matches(item, doc.id, kind, page, needle)), None)
            related = [b for b in result.context_blocks
                       if (b.source_metadata or {}).get('relation_expansion')]
            row = {'probe': name, 'question': question, 'expected_kind': kind,
                   'expected_page': page, 'expected_text': needle, 'first_rank': rank,
                   'elapsed_ms': round((time.perf_counter() - start) * 1000),
                   'hits': [{k: hit.get(k) for k in ('id', 'seq', 'block_type', 'page', 'content')}
                            for hit in result.sources],
                   'relation_expansions': [b.source_metadata['relation_expansion'] for b in related]}
            rows.append(row)
            for k in (1, 3, 5, 10):
                totals[f'hits@{k}'] += int(rank is not None and rank <= k)
            totals['queries_with_relation_expansion'] += int(bool(related))
            print(name, rank, len(related), flush=True)
    report = {'metric': 'query hit rate for document/type/page/keyword evidence',
              'top_k': 10, 'document_id': args.document_id, 'query_count': len(rows),
              **totals, 'queries': rows}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(dict(totals), flush=True)


if __name__ == '__main__':
    main()
