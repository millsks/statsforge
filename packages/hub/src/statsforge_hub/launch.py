"""Decide whether a session may start, and with exactly what access.

This is the security boundary between teams. Everything the browser sends is
treated as a request; the decision uses only the groups held by the hub.
"""

import hashlib
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from .claims import WRITER_ROLES
from .settings import Pack, Settings, Team


class LaunchDenied(Exception):
    """The request isn't allowed. The message is safe to show to the user."""


@dataclass(frozen=True)
class Launch:
    username: str
    team: Team
    pack: Pack
    can_write: bool = False
    job: str = ""  # the run of a scheduled job, or empty for a person's session
    image: str = ""  # for a run that is repeated: the one that it had, if there are images

    @property
    def user_slug(self) -> str:
        return safe_name(self.username)

    @property
    def team_slug(self) -> str:
        return f"{self.team.organization}--{self.team.name}"


def safe_name(name: str) -> str:
    """A name safe for paths and Kubernetes objects, and unique per username."""
    if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) and len(name) <= 40:
        return name
    stem = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24].strip("-") or "user"
    return f"{stem}---{hashlib.sha256(name.encode()).hexdigest()[:12]}"


def available_teams(settings: Settings, groups: Iterable[str]) -> list[Team]:
    """Teams the user belongs to that an administrator has also set up."""
    found = (settings.team(group) for group in sorted(set(groups)))
    return [team for team in found if team]


def has_write_role(team_key: str, groups: Iterable[str]) -> bool:
    return any(f"{team_key}:{role}" in groups for role in WRITER_ROLES)


def resolve_job(
    settings: Settings,
    username: str,
    groups: Iterable[str],
    team_key: str,
    pack: str,
    run: str,
    image: str = "",
    repeat: bool = False,
) -> Launch:
    """The same rules for a scheduled job. How many run at once is up to the scheduler, which makes the others wait."""
    groups, team = set(groups), settings.team(team_key)
    if not team or not team.jobs or team_key not in groups:
        raise LaunchDenied("The team's job account has no access to the team.")
    if pack not in settings.organizations[team.organization].packs:
        raise LaunchDenied("That pack isn't available to this organization.")
    # A repeated run must not replace files that the first one made. The gateway sees to the tables.
    can_write = has_write_role(team.key, groups) and not repeat
    return Launch(username, team, settings.packs[pack], can_write, run, image)


def resolve_launch(
    settings: Settings,
    username: str,
    groups: Iterable[str],
    requested: dict,
    running_teams: Iterable[str],
) -> Launch:
    groups = set(groups)
    team_key, pack_name = requested.get("team"), requested.get("pack")

    allowed = {team.key: team for team in available_teams(settings, groups)}
    if not isinstance(team_key, str) or team_key not in allowed:
        raise LaunchDenied("You don't have access to that team.")
    team = allowed[team_key]
    organization = settings.organizations[team.organization]

    if not isinstance(pack_name, str) or pack_name not in organization.packs:
        raise LaunchDenied("That pack isn't available to this organization.")

    running = Counter(running_teams)
    if running[team.key] >= team.max_sessions:
        raise LaunchDenied(f"{team.title} is already running its limit of sessions.")
    in_organization = sum(n for key, n in running.items() if key.split("/")[0] == team.organization)
    if in_organization >= organization.max_sessions:
        raise LaunchDenied(f"{organization.title} is already running its limit of sessions.")

    return Launch(username, team, settings.packs[pack_name], has_write_role(team.key, groups))
