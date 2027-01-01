"""What a form asks its readers, and whether what they answered may reach the program.

An answer is always one of the values that the author allowed, or of the kind and size that they named. It reaches the
program as a value, and never as code.
"""

import math
import re
from datetime import date, timedelta

MOST_QUESTIONS, MOST_OPTIONS = 20, 500
LONGEST_NAME, LONGEST_LABEL, LONGEST_HELP, LONGEST_TEXT = 40, 100, 300, 1000
USUAL_TEXT = 100  # characters that a reader can type, unless the author says otherwise
CHOICE, DATE, NUMBER, TEXT, YES_NO = "choice", "date", "number", "text", "yes_no"
COMMON = {"type", "label", "help", "default", "optional"}
MORE = {
    CHOICE: {"options", "many"},
    DATE: {"min", "max"},
    NUMBER: {"min", "max", "whole"},
    TEXT: {"max_length"},
    YES_NO: set(),
}
TODAY = re.compile(r"today(?:([+-])(\d{1,5}))?")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class BadQuestion(ValueError):
    """For the author. The message is safe to show."""


class BadAnswer(ValueError):
    """For the reader. The message says what to enter."""


# --- For the author ----------------------------------------------------------------------


def check_questions(asked, taken=()) -> list[dict]:
    """The questions of a form, in order, from names and what each one allows. ``taken`` are its fixed parameters."""
    if not isinstance(asked, dict) or len(asked) > MOST_QUESTIONS:
        raise BadQuestion(f"ask is a table with a name for each question, and at most {MOST_QUESTIONS} of them.")
    found = []
    for name, about in asked.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name) or len(name) > LONGEST_NAME:
            raise BadQuestion(f"{name!r} can't name a question. Use letters, numbers and underscores.")
        if name in taken:
            raise BadQuestion(f"{name} is both a parameter and a question. Readers could not change it.")
        try:
            found.append({"name": name} | _question(name, about))
        except BadQuestion as error:
            raise BadQuestion(f"{name}: {error}") from None
    return found


def _question(name: str, about) -> dict:
    kind = about.get("type") if isinstance(about, dict) else None
    if kind not in MORE:
        raise BadQuestion(f"type is one of {', '.join(MORE)}.")
    if unknown := set(about) - COMMON - MORE[kind]:
        raise BadQuestion(f"a question of type {kind} has no {', '.join(sorted(unknown))}.")
    found = {"type": kind, "optional": _flag(about, "optional")}
    found["label"] = _words(about, "label", LONGEST_LABEL) or name.replace("_", " ").capitalize()
    found["help"] = _words(about, "help", LONGEST_HELP)
    found |= {CHOICE: _choice, DATE: _date, NUMBER: _number, TEXT: _text, YES_NO: lambda _: {}}[kind](about)
    default = about.get("default")
    if default is None:
        return found | {"default": False if kind == YES_NO else None}
    found["default"] = default
    if kind == YES_NO:
        if not isinstance(default, bool):
            raise BadQuestion("default is true or false.")
    elif kind == DATE:
        _day(default, date.today(), "default")
        found["default"] = str(default)
    else:  # it has to be something that a reader could have answered
        several = default if isinstance(default, list | tuple) and found.get("many") else [default]
        try:
            found["default"] = _answer(found, [str(one) for one in several], date.today())
        except BadAnswer as error:
            raise BadQuestion(f"default doesn't fit. {error}") from None
    return found


def _flag(about: dict, name: str) -> bool:
    value = about.get(name, False)
    if not isinstance(value, bool):
        raise BadQuestion(f"{name} is true or false.")
    return value


def _words(about: dict, name: str, most: int) -> str:
    value = about.get(name) or ""
    if not isinstance(value, str) or len(value) > most:
        raise BadQuestion(f"{name} is text of up to {most} characters.")
    return value.strip()


def _choice(about: dict) -> dict:
    options = about.get("options")
    if isinstance(options, dict):
        pairs = [[value, label] for value, label in options.items()]
    elif isinstance(options, list | tuple):
        pairs = [[value, str(value)] for value in options]
    else:
        pairs = []
    if not 0 < len(pairs) <= MOST_OPTIONS:
        raise BadQuestion(f"options is a list, or a table of values with what people see, and at most {MOST_OPTIONS}.")
    for value, label in pairs:
        simple = isinstance(value, str | int | float) and not isinstance(value, bool)
        if not simple or not isinstance(label, str) or not label.strip() or len(label) > LONGEST_LABEL:
            raise BadQuestion(f"each of the options is text or a number, of up to {LONGEST_LABEL} characters.")
    if len({str(value) for value, _ in pairs}) < len(pairs):
        raise BadQuestion("two of the options are the same.")
    return {"options": pairs, "many": _flag(about, "many")}


def _date(about: dict) -> dict:
    found = {}
    for name in ("min", "max"):
        if about.get(name) is not None:
            _day(about[name], date.today(), name)
            found[name] = str(about[name])
    return found


def _day(value, today: date, name: str = "") -> date:
    """A day that the author named: 2026-12-31, today, or today and some days before or after it."""
    if moved := TODAY.fullmatch(str(value)):
        return today + timedelta(days=int(f"{moved[1]}{moved[2]}") if moved[1] else 0)
    try:
        if DAY.fullmatch(str(value)):
            return date.fromisoformat(str(value))
    except ValueError:
        pass
    raise BadQuestion(f"{name} is a date such as 2026-12-31, or today, or today-30.")


def _number(about: dict) -> dict:
    found = {"whole": _flag(about, "whole")}
    for name in ("min", "max"):
        value = about.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise BadQuestion(f"{name} is a number.")
        found[name] = value
    if found.get("min", -math.inf) > found.get("max", math.inf):
        raise BadQuestion("min is larger than max.")
    return found


def _text(about: dict) -> dict:
    most = about.get("max_length", USUAL_TEXT)
    if isinstance(most, bool) or not isinstance(most, int) or not 0 < most <= LONGEST_TEXT:
        raise BadQuestion(f"max_length is a whole number, and {LONGEST_TEXT} at most.")
    return {"max_length": most}


# --- For the reader ----------------------------------------------------------------------


def for_form(question: dict, today: date, given: list[str] | None = None) -> dict:
    """What the page needs to show a question, with its usual answer, or with what someone has just entered."""
    shown = dict(question)
    if question["type"] == DATE:
        shown |= {name: _day(question[name], today).isoformat() for name in ("min", "max") if name in question}
    shown["value"] = given if given is not None else as_entered(question, usual(question, today))
    return shown


def usual(question: dict, today: date):
    """The answer that the form starts with."""
    default = question["default"]
    return _day(default, today).isoformat() if question["type"] == DATE and default is not None else default


def as_entered(question: dict, value) -> list[str]:
    """An answer the way a browser would send it."""
    if question["type"] == YES_NO:
        return ["yes"] if value else []
    return [] if value is None else [str(one) for one in value] if isinstance(value, list) else [str(value)]


def answers(questions: list[dict], entered: dict[str, list[str]], today: date) -> tuple[dict, dict[str, str]]:
    """The values for the program, and what is wrong with the others. Anything that wasn't asked is left out."""
    values, problems = {}, {}
    for question in questions:
        name = question["name"]
        try:
            values[name] = _answer(question, entered.get(name, []), today)
        except BadAnswer as error:
            problems[name] = str(error)
    return values, problems


def _answer(question: dict, entered: list[str], today: date):
    kind, entered = question["type"], [one.strip() for one in entered]
    if kind == YES_NO:
        return any(entered)
    entered = [one for one in entered if one]
    if not entered:
        if question["optional"]:
            return [] if question.get("many") else None
        raise BadAnswer("Choose at least one." if question.get("many") else "This needs an answer.")
    if kind == CHOICE:
        known = {str(value): value for value, _ in question["options"]}
        if any(one not in known for one in entered):
            raise BadAnswer("Choose one from the list.")
        chosen = [value for text, value in known.items() if text in entered]
        return chosen if question["many"] else known[entered[0]]
    return {DATE: _as_date, NUMBER: _as_number, TEXT: _as_text}[kind](question, entered[0], today)


def _as_date(question: dict, text: str, today: date) -> str:
    try:
        found = date.fromisoformat(text) if DAY.fullmatch(text) else None
    except ValueError:
        found = None
    if found is None:
        raise BadAnswer("Enter a date, such as 2026-12-31.")
    if "min" in question and found < (first := _day(question["min"], today)):
        raise BadAnswer(f"The first day is {first.isoformat()}.")
    if "max" in question and found > (last := _day(question["max"], today)):
        raise BadAnswer(f"The last day is {last.isoformat()}.")
    return found.isoformat()


def _as_number(question: dict, text: str, today: date):
    if not re.fullmatch(r"[+-]?(\d{1,15}(\.\d{0,15})?|\.\d{1,15})", text):
        raise BadAnswer("Enter a number, such as 1500 or 2.5.")
    value = float(text)
    if value.is_integer():
        value = int(value)
    elif question["whole"]:
        raise BadAnswer("Enter a whole number.")
    if value < question.get("min", -math.inf):
        raise BadAnswer(f"The least is {question['min']}.")
    if value > question.get("max", math.inf):
        raise BadAnswer(f"The most is {question['max']}.")
    return value


def _as_text(question: dict, text: str, today: date) -> str:
    if len(text) > question["max_length"]:
        raise BadAnswer(f"Use {question['max_length']} characters at most.")
    if not text.isprintable():
        raise BadAnswer("Use one line of ordinary text.")
    return text


def in_words(questions: list[dict], values: dict) -> list[tuple[str, str]]:
    """Each question with the answer that someone gave, for people."""
    found = []
    for question in questions:
        value = values.get(question["name"])
        if question["type"] == YES_NO:
            said = "Yes" if value else "No"
        elif question["type"] == CHOICE:
            labels = {str(one): label for one, label in question["options"]}
            chosen = value if isinstance(value, list) else [] if value is None else [value]
            said = ", ".join(labels.get(str(one), str(one)) for one in chosen)
        else:
            said = "" if value is None else str(value)
        found.append((question["label"], said or "Not given"))
    return found
