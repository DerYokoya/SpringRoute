from decimal import Decimal

import pytest

from app.scoring import (
    candidate_messages,
    exact_match_score,
    field_f1_score,
    judge_messages,
    parse_fields,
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
    assert "field" in candidate_messages("extraction", "Ticket")[0]["content"]
    assert "shortest" in candidate_messages("constrained_qa", "Ticket")[0]["content"]
    with pytest.raises(ValueError, match="Unsupported"):
        candidate_messages("unsupported", "Ticket")
    messages = judge_messages("Use the rubric", "source", "summary")
    assert '"source":"source"' in messages[1]["content"]


def test_parse_fields_reads_lines_and_json():
    assert parse_fields("Name: Ada\nAge: 36") == {"name": "Ada", "age": "36"}
    assert parse_fields('{"city": "Perth", "zip": "6000"}') == {
        "city": "Perth", "zip": "6000",
    }
    assert parse_fields("no fields here") == {}


def test_field_f1_scores_per_field_against_reference():
    reference = "name: Marta Ruiz\norder_id: A-1042\nissue: lamp damaged"
    perfect = "name: Marta Ruiz\norder_id: A-1042\nissue: lamp damaged"
    assert field_f1_score(perfect, reference) == Decimal(1)
    missing = "name: Marta Ruiz\norder_id: A-1042"
    assert field_f1_score(missing, reference) == Decimal("0.6667")
    partial = "name: Marta\norder_id: A-1042\nissue: unknown"
    assert field_f1_score(partial, reference) == Decimal("0.5556")


def test_field_f1_rejects_empty_reference():
    with pytest.raises(ValueError, match="no parseable fields"):
        field_f1_score("anything", "no fields")
