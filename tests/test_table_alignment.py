from backend.app.services.table_alignment import align_table_rows
from backend.app.services.weknora_reader import SourceSpan


def test_unique_page_is_only_candidate_not_cell_verified():
    raw = "IO8 LCD_G6 ADC_IN REMOTE_OUT"
    spans = (SourceSpan(0, len(raw), '{"type":"pdf","page":11}'),)
    row = "|12|IO8|LCD_G6 ADC_IN|REMOTE_OUT|N|description|"
    result = align_table_rows(row, raw, spans)[0]
    assert result.status == "candidate"
    assert result.candidate_pages == (11,)


def test_multiple_pages_and_identifier_free_continuation_are_not_verified():
    raw = "IO46 I2S_SCK IO46 I2S_SCK"
    spans = (SourceSpan(0, 12, '{"type":"pdf","page":11}'),
             SourceSpan(13, len(raw), '{"type":"pdf","page":12}'))
    results = align_table_rows(
        "|16|IO46|I2S_SCK|\n| | |音频的 SCK 信号|", raw, spans,
    )
    assert results[0].status == "ambiguous"
    assert results[1].status == "unresolved"


def test_identifier_boundaries_do_not_match_io80():
    raw = "IO80 LCD_G6"
    result = align_table_rows(
        "|IO8|LCD_G6|", raw,
        (SourceSpan(0, len(raw), '{"type":"pdf","page":1}'),),
    )[0]
    assert result.status == "unresolved"
