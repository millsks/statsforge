"""Check what someone asked a job to be, whether it comes from a notebook or from a release."""

import json

from . import job_chains
from .claims import is_slug
from .jobs import JobError, check_schedule
from .settings import Settings, SettingsError, Team, check_notify

MOST_CODE, MOST_PARAMETERS = 5 << 20, 64 << 10
NUMBERS = (("retries", 0, 5), ("retry_minutes", 5, 24 * 60), ("late_after", 0, 7 * 24 * 60))


def check_code(file: str, code: bytes):
    if not file.endswith((".py", ".ipynb")) or len(file) > 200:
        raise JobError("It has to be a .py file or a notebook.")
    if not code or len(code) > MOST_CODE:
        raise JobError(f"The file has to hold something, and at most {MOST_CODE >> 20} MB.")


def check(name: str, asked: dict, team: Team, settings: Settings, jobs: dict[str, dict]) -> dict:
    """The values to store. ``jobs`` are the team's others, which this one may follow. Raises JobError."""

    def text(key):
        value = asked.get(key, "")
        if not isinstance(value, str):
            raise JobError(f"{key} has to be text.")
        return value.strip()

    if not is_slug(name):
        raise JobError("Name the job with lowercase letters, numbers and single hyphens.")
    pack = text("pack")
    if pack not in settings.organizations[team.organization].packs:
        raise JobError(f"This organization has no pack called {pack!r}.")
    parameters = asked.get("parameters", {})
    if not isinstance(parameters, dict) or len(as_json(parameters)) > MOST_PARAMETERS:
        raise JobError("Parameters are names with values, and at most 64 KB together.")
    schedule, zone = " ".join(text("schedule").split()), text("time_zone")
    if schedule and not zone:
        raise JobError("Give the time zone of the schedule, such as America/Chicago.")
    check_schedule(schedule, zone)
    try:
        follows = job_chains.check(name, asked.get("after", []), jobs, schedule)
        notify = check_notify(asked.get("notify", []), team.key, settings.email, settings.channels)
    except (job_chains.ChainError, SettingsError) as error:
        raise JobError(str(error)) from None
    numbers = {}
    for key, usual, most in NUMBERS:
        value = asked.get(key, usual)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= most:
            raise JobError(f"{key} is a whole number, and {most} at most.")
        numbers[key] = value
    return {
        **numbers,
        "follows": follows,
        "notify": list(notify),
        "pack": pack,
        "parameters": parameters,
        "schedule": schedule,
        "time_zone": zone,
    }


def as_json(parameters: dict) -> str:
    try:
        return json.dumps(parameters)
    except TypeError:  # TOML has dates, and JSON doesn't
        raise JobError("Parameters hold text, numbers, true or false, lists and tables. Put dates in quotes.") from None
