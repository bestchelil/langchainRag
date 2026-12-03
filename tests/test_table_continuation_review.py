from backend.app.services.table_continuation_review import find_continuation_candidates


def test_cross_table_description_is_review_only_and_keeps_line_numbers():
    text = "|16|IO46|N|RGB signal|\n\n| | | |audio SCK|\n|---|---|---|---|"
    result = find_continuation_candidates(text)
    assert len(result) == 1
    assert result[0].previous_line == 1
    assert result[0].continuation_line == 3
    assert result[0].status == "needs_review"


def test_prose_boundary_or_different_columns_prevents_candidate():
    assert find_continuation_candidates("|16|IO46|x|\nparagraph\n| | |tail|") == []
    assert find_continuation_candidates("|16|IO46|x|\n\n| |tail|") == []


def test_adjacent_empty_key_is_not_assumed_cross_page():
    assert find_continuation_candidates("|16|IO46|x|\n| | |tail|") == []


def test_escaped_pipe_is_excluded():
    assert find_continuation_candidates("|16|IO46|x\\|y|\n\n| | |tail|") == []
