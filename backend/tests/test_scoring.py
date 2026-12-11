from decimal import Decimal

import pytest

from app.scoring import (
    candidate_messages,
    exact_match_score,
    judge_messages,
    parse_judge_score,
)


def test_exact_match_is_case_and_whitespace_insensitive():
    assert exact_match_score("  BILLING\n", "billing") == Decimal(1)
    assert exact_match_score("account_access", "billing") == Decimal(0)


@pytest.mark.parametrize(
    ("output", "expected"),
    [("0", Decimal(0)), ("2", Decimal("0.5")), ("4", Decimal(1))],
)
def test_parse_judge_score(output, expected):
    assert parse_judge_score(output) == expected


def test_parse_judge_score_rejects_nonconforming_output():
    with pytest.raises(ValueError, match="exactly one integer"):
        parse_judge_score("Score: 4")


def test_messages_use_task_specific_instructions_and_encode_judge_data():
    assert "billing" in candidate_messages("classification", "Ticket")[0]["content"]
    with pytest.raises(ValueError, match="Unsupported"):
        candidate_messages("unsupported", "Ticket")
    messages = judge_messages("Use the rubric", "source", "summary")
    assert '"source":"source"' in messages[1]["content"]
