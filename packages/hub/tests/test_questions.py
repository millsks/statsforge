"""What a form may ask, and which answers reach the program."""

from datetime import date

import pytest
from statsforge_hub.questions import BadQuestion, answers, as_entered, check_questions, for_form, in_words

DAY = date(2026, 12, 31)


def one(**about):
    return check_questions({"it": about})[0]


def entered(question, *given):
    values, problems = answers([question], {"it": list(given)}, DAY)
    return problems.get("it") or values["it"]


def test_a_choice_is_one_of_the_options_and_nothing_else():
    region = one(type="choice", options=["North", "South"])
    assert entered(region, "South") == "South"
    for wrong in ("", "north", "North'; drop table alerts; --", "East"):
        assert entered(region, wrong).startswith(("Choose", "This")), wrong
    assert entered(one(type="choice", options=[10, 2.5, "x"]), "10") == 10  # a number stays one
    table = one(type="choice", options={"N": "North", "S": "South"})
    assert entered(table, "N") == "N" and entered(table, "North").startswith("Choose")


def test_several_choices_come_once_each_and_in_the_order_of_the_list():
    regions = one(type="choice", options=["a", "b", "c"], many=True, default=["b"])
    assert regions["default"] == ["b"]
    assert entered(regions, "c", "a", "c") == ["a", "c"]
    assert entered(regions, "a", "z") == "Choose one from the list."
    assert entered(regions) == "Choose at least one."
    assert answers([regions | {"optional": True}], {}, DAY) == ({"it": []}, {})


def test_dates_stay_within_their_limits_which_move_with_the_calendar():
    since = one(type="date", min="2026-01-01", max="today", default="today-30")
    assert entered(since, "2026-12-31") == "2026-12-31"
    assert "first day is 2026-01-01" in entered(since, "2025-12-31")
    assert "last day is 2026-12-31" in entered(since, "2027-01-01")
    for wrong in ("2026-02-30", "20261201", "today", "12/01/2026", "2026-W01-1"):
        assert entered(since, wrong).startswith("Enter a date"), wrong
    shown = for_form(since, DAY)
    assert (shown["min"], shown["max"], shown["value"]) == ("2026-01-01", "2026-12-31", ["2026-12-01"])
    assert one(type="date", default=date(2026, 5, 1))["default"] == "2026-05-01"  # as TOML gives it


def test_numbers():
    least = one(type="number", min=0, max=1000)
    assert entered(least, " 2.50 ") == 2.5 and entered(least, "7") == 7 and isinstance(entered(least, "7.0"), int)
    assert entered(least, "-1") == "The least is 0." and entered(least, "1000.1") == "The most is 1000."
    for wrong in ("1e9", "nan", "inf", "1,000", "0x10", "9" * 400, "١٢x", "1_000"):
        assert entered(least, wrong).startswith("Enter a number"), wrong
    assert entered(one(type="number", whole=True), "2.5") == "Enter a whole number."


def test_text_is_one_short_line():
    name = one(type="text", max_length=10)
    assert entered(name, " O'Brien ") == "O'Brien"
    assert entered(name, "x" * 11) == "Use 10 characters at most."
    for wrong in ("a\nb", "a\x00b", "a\x1b[31m", "a\u202eb"):
        assert entered(name, wrong) == "Use one line of ordinary text.", wrong


def test_yes_or_no_and_what_may_be_left_out():
    assert entered(one(type="yes_no"), "yes") is True and entered(one(type="yes_no")) is False
    for kind, more in (("text", {}), ("date", {}), ("number", {}), ("choice", {"options": ["a"]})):
        assert entered(one(type=kind, **more)) == "This needs an answer."
        assert answers([one(type=kind, optional=True, **more)], {}, DAY) == ({"it": None}, {})


def test_what_nobody_asked_is_left_out():
    values, problems = answers([one(type="text")], {"it": ["a"], "library": ["payroll"]}, DAY)
    assert values == {"it": "a"} and not problems


@pytest.mark.parametrize(
    ("about", "message"),
    [
        ({}, "type is one of"),
        ("text", "type is one of"),
        ({"type": "sql"}, "type is one of"),
        ({"type": "text", "options": []}, "has no options"),
        ({"type": "choice"}, "options is a list"),
        ({"type": "choice", "options": []}, "options is a list"),
        ({"type": "choice", "options": list(range(501))}, "at most 500"),
        ({"type": "choice", "options": ["1", 1]}, "the same"),
        ({"type": "choice", "options": [True]}, "text or a number"),
        ({"type": "choice", "options": ["a"], "default": "b"}, "default doesn't fit"),
        ({"type": "choice", "options": ["a"], "default": ["a", "a"]}, "default doesn't fit"),
        ({"type": "date", "min": "soon"}, "min is a date"),
        ({"type": "date", "default": "2026-02-30"}, "default is a date"),
        ({"type": "number", "min": 2, "max": 1}, "larger"),
        ({"type": "number", "min": "1"}, "min is a number"),
        ({"type": "number", "max": 5, "default": 6}, "default doesn't fit"),
        ({"type": "text", "max_length": 0}, "max_length"),
        ({"type": "text", "optional": "yes"}, "true or false"),
        ({"type": "yes_no", "default": "yes"}, "true or false"),
        ({"type": "text", "label": "x" * 101}, "up to 100"),
    ],
)
def test_questions_that_make_no_sense_are_refused(about, message):
    with pytest.raises(BadQuestion, match=message):
        check_questions({"it": about})


def test_names_of_questions():
    for wrong in ("a b", "1st", "_x", "a.b", "x" * 41, ""):
        with pytest.raises(BadQuestion, match="can't name a question"):
            check_questions({wrong: {"type": "text"}})
    with pytest.raises(BadQuestion, match="both a parameter and a question"):
        check_questions({"library": {"type": "text"}}, {"library": "fraud"})
    with pytest.raises(BadQuestion, match="at most 20"):
        check_questions({f"q{number}": {"type": "text"} for number in range(21)})


def test_answers_in_words_and_back_as_someone_entered_them():
    asked = check_questions(
        {
            "region": {"type": "choice", "options": {"N": "North", "S": "South"}, "many": True},
            "from_day": {"type": "date", "optional": True},
            "all": {"type": "yes_no", "label": "All of it"},
        }
    )
    values = {"region": ["N", "S"], "from_day": None, "all": True}
    assert in_words(asked, values) == [("Region", "North, South"), ("From day", "Not given"), ("All of it", "Yes")]
    back = {one["name"]: as_entered(one, values[one["name"]]) for one in asked}
    assert answers(asked, back, DAY)[0] == values
