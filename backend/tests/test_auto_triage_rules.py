"""Unit tests for the keyword backup used when the AI cannot classify a complaint."""

import pytest

from app.services.auto_triage_rules import rule_based_triage

ALL = {f"C{n:03d}" for n in range(1, 31)}


@pytest.mark.parametrize(
    ("text", "category_id"),
    [
        ("mere ghar mein paani nhi aa raha", "C004"),
        ("Mere ghar mein paani nahi aa raha.", "C004"),
        ("हमारे घर में पानी नहीं आ रहा", "C004"),
        ("आमच्या घरी पाणी येत नाही", "C004"),
        ("No water supply since morning", "C004"),
        ("Main pipeline leakage near school gate", "C003"),
        ("gande paani ki shikayat, smelly water", "C005"),
        ("Big pothole on the main road", "C001"),
        ("sadak par gaddha hai", "C001"),
        ("streetlight not working in our lane", "C009"),
        ("A live wire is hanging and sparking near the bus stop", "C010"),
        ("kachra gadi nahi aayi", "C006"),
        ("नाली जाम हो गई है", "C008"),
        ("bus stop shelter is broken", "C021"),
    ],
)
def test_rules_pick_expected_category(text, category_id):
    match = rule_based_triage(text, ALL)
    assert match is not None, text
    assert match[0] == category_id
    assert 0.5 < match[2] <= 0.80


def test_rules_return_none_for_unclear_text():
    assert rule_based_triage("Something is wrong with my situation and nobody helps.", ALL) is None


def test_rules_never_return_category_missing_from_active_policy():
    assert rule_based_triage("no water supply", {"C001"}) is None


def test_rules_do_not_match_inside_other_words():
    # "park" must not match "sparkling"; "nal" must not match "national".
    assert rule_based_triage("the national sparkling event", ALL) is None



def test_rule_based_matches_lists_every_department_named():
    from app.services.auto_triage_rules import rule_based_matches

    found = rule_based_matches(
        "ghar mein paani nahi aa raha aur pole se khula tar latak raha hai", {"C004", "C010"}
    )
    assert {cid for cid, _ in found} == {"C004", "C010"}
