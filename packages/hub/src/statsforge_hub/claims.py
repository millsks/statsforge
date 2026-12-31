"""Turn identity provider entitlements into team memberships.

By default an entitlement looks like ``statsforge:retail-banking:fraud-analytics:member``.
A site can change that pattern, or list its own names one by one. Every pattern starts with
a prefix that only Statsforge uses. Anything malformed is ignored, so a mistake in the IdP
can only remove access.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

# "reader" can look at a team's shared data. "member" and "admin" can also change it.
ROLES = ("reader", "member", "admin")
WRITER_ROLES = ("member", "admin")
# For people outside the team. It opens the pages that the team shares, and nothing else, so it isn't belonging.
VIEWER = "viewer"
# The hub passes claims that data rules mention to the gateway as groups. Team groups always have a / before the :.
CLAIM_GROUP = "claim:"
# Who may see the page for administrators, whatever team it is about. No team's group can look like this.
PLATFORM_GROUP = "platform-admin"
PLATFORM_ENTITLEMENT = "statsforge:platform:admin"

# No doubled hyphens: "--" separates organization from team in resource names,
# so allowing it here would let two different teams share one volume name.
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def is_slug(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 40 and _SLUG.fullmatch(value) is not None


@dataclass(frozen=True, order=True)
class Membership:
    organization: str
    team: str
    role: str

    @property
    def key(self) -> str:
        return f"{self.organization}/{self.team}"


DEFAULT_PATTERN = "statsforge:{organization}:{team}:{role}"
_FIELDS = ("organization", "team", "role")


def _compile(pattern: str) -> re.Pattern:
    pieces = re.split(r"\{(\w+)\}", pattern)
    literals, fields = pieces[::2], pieces[1::2]
    if sorted(fields) != sorted(_FIELDS):
        raise ValueError("the pattern needs {organization}, {team} and {role}, each once")
    if not literals[0]:
        raise ValueError("the pattern must start with fixed text, so other applications' entitlements don't match")
    for between in literals[1:-1]:
        # With "-" between names, a-b-c could mean team c in a-b, or team b-c in a.
        if not re.search(r"[^A-Za-z0-9-]", between):
            raise ValueError("separate names with a character they can't contain, such as : or _")
    expression = re.escape(literals[0])
    for field, literal in zip(fields, literals[1:], strict=True):
        expression += f"(?P<{field}>[a-z0-9-]+){re.escape(literal)}"
    return re.compile(expression)


def parse_membership(value: object) -> Membership | None:
    """Read ``organization/team:role``, the form used in the settings file."""
    team, _, role = value.partition(":") if isinstance(value, str) else ("", "", "")
    organization, _, name = team.partition("/")
    if is_slug(organization) and is_slug(name) and role in (*ROLES, VIEWER):
        return Membership(organization, name, role)
    return None


class EntitlementRules:
    """How this site's IdP names team roles: one pattern, plus exact names that don't fit it."""

    def __init__(self, pattern: str = DEFAULT_PATTERN, names: dict[str, str] | None = None):
        self._pattern = _compile(pattern) if pattern else None
        self._names = {}
        for name, target in (names or {}).items():
            membership = parse_membership(target)
            if membership is None:
                raise ValueError(
                    f"{name!r} must point to organization/team:role, with role {', '.join((*ROLES, VIEWER))}"
                )
            self._names[name] = membership
        if not self._pattern and not self._names:
            raise ValueError("set a pattern, or list entitlement names")

    @property
    def named(self) -> set[Membership]:
        return set(self._names.values())

    def _read(self, value: object) -> Membership | None:
        if not isinstance(value, str):
            return None
        if value in self._names:
            return self._names[value]
        match = self._pattern.fullmatch(value) if self._pattern else None
        return parse_membership("{organization}/{team}:{role}".format(**match.groupdict())) if match else None

    def parse(self, values: object) -> set[Membership]:
        return {membership for value in as_list(values) if (membership := self._read(value))}


def as_list(values: object) -> list:
    """What a claim holds. One entry may come without a list, and anything else counts as nothing."""
    if isinstance(values, str):
        return [values]
    return list(values) if isinstance(values, Iterable) and not isinstance(values, (bytes, dict)) else []


def claims_in(groups) -> frozenset[str]:
    """The entries that data rules mention, out of someone's groups."""
    return frozenset(group.removeprefix(CLAIM_GROUP) for group in groups if group.startswith(CLAIM_GROUP))
