from backend.scripts.eval_qa_holdout import citation_header, matching


def test_strict_evidence_checks_filename_page_type_and_needle():
    gold = {'filename': 'manual.pdf', 'page': 26, 'kind': 'code', 'needle': 'Ｘ  = 1'}
    row = {'filename': 'manual.pdf', 'page': 25, 'block_type': 'code',
           'content': 'if (X =\n1) {}', 'source_metadata': {'pages': [25, 26]}}
    assert matching(row, gold, check_type=True)
    assert not matching({**row, 'source_metadata': {}}, gold, check_type=True)
    assert not matching({**row, 'filename': 'other.pdf'}, gold, check_type=True)
    assert not matching({**row, 'content': 'if (X = 2) {}'}, gold, check_type=True)
    assert not matching({**row, 'block_type': 'prose'}, gold, check_type=True)
    assert matching({**row, 'block_type': 'mixed'}, gold, check_type=False)


def test_table_evidence_ignores_rendered_cell_separators_but_not_missing_underscores():
    gold = {'filename': 'manual.pdf', 'page': 211, 'kind': 'table',
            'needle': 'lv_canvas_set_px_opa() 设置透明度'}
    row = {'filename': 'manual.pdf', 'page': 211, 'block_type': 'table',
           'content': 'lv_canvas_set_px_opa() | 设置透明度'}
    assert matching(row, gold, check_type=True)
    assert matching({**row, 'block_type': None}, gold, check_type=False)
    assert not matching({**row, 'content': 'lv canvas set px opa()\n_ _ _ _ | 设置透明度'},
                        gold, check_type=True)
    assert not matching(row, {**gold, 'kind': 'code'}, check_type=False)


def test_citations_use_displayed_page_and_one_based_parent():
    row = {'filename': 'manual.pdf', 'page': 4, 'parent_seq': 2}
    assert citation_header(row) == '【manual.pdf · 父块#3 · 第4页】'
    assert citation_header({**row, 'page': None}) == '【manual.pdf · 父块#3】'
