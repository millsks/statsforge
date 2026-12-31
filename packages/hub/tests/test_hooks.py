import asyncio
import inspect
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from statsforge_hub.settings import load_settings

pytest.importorskip("jupyterhub", reason="JupyterHub doesn't run here")

from jupyterhub import orm
from statsforge_hub.hooks import make_apply_user_options
from tornado import web

ROOT = Path(__file__).parents[3]
FRAUD, OTHER = "retail-banking/fraud-analytics", "retail-banking/other"


class Hub:
    """JupyterHub's own tables, with stand-ins for the objects around them."""

    def __init__(self):
        self.db = orm.new_session_factory("sqlite:///:memory:")()
        self.engine = self.db.get_bind()
        self.settings = load_settings(ROOT / "statsforge.toml")
        self.users = {}
        self.apply = make_apply_user_options(self.settings)

    def register(self, name, team=FRAUD, pending="spawn"):
        """What JupyterHub does before it checks a launch."""
        user = orm.User(name=name, groups=[self.group(FRAUD)])
        row = orm.Spawner(name="", user=user, server=orm.Server(), user_options={"team": team, "pack": "data-science"})
        self.db.add_all([user, row])
        self.db.commit()
        spawner = SimpleNamespace(
            db=self.db,
            orm_spawner=row,
            name="",
            pending=pending,
            log=logging.getLogger("test"),
            apply_launch=lambda launch, settings: None,
        )
        spawner.user = SimpleNamespace(
            name=name, groups=user.groups, spawners={"": spawner}, settings={"users": self.users}
        )
        self.users[user.id] = spawner.user
        return spawner

    def group(self, name):
        return self.db.query(orm.Group).filter_by(name=name).first() or orm.Group(name=name)

    def check(self, spawner):
        try:
            self.apply(spawner, spawner.orm_spawner.user_options)
        except web.HTTPError as error:
            assert error.status_code == 403
            spawner.pending = "stop"  # its record stays until JupyterHub has cleaned up
            return False
        return True

    def clean_up(self, spawner):
        spawner.orm_spawner.server = None
        self.db.commit()


@pytest.fixture
def hub():
    hub = Hub()
    yield hub
    hub.db.close()
    hub.engine.dispose()


def test_launches_that_arrive_together_fill_the_limit_exactly(hub):
    launches = [hub.register(f"user{number}") for number in range(12)]
    assert [hub.check(launch) for launch in launches] == [True] * 5 + [False] * 7


def test_a_place_opens_only_when_a_session_has_stopped(hub):
    running = [hub.register(f"user{number}") for number in range(5)]
    assert all(hub.check(session) for session in running)
    for session in running:
        session.pending = None
    running[0].pending = "stop"
    assert not hub.check(hub.register("early"))
    hub.clean_up(running[0])
    assert hub.check(hub.register("next"))
    assert not hub.check(hub.register("late"))


def test_a_second_launch_has_to_earn_its_place_again(hub):
    again = hub.register("again")
    assert hub.check(again)
    hub.clean_up(again)
    again.orm_spawner.server, again.pending = orm.Server(), "spawn"
    hub.db.commit()
    others = [hub.register(f"user{number}") for number in range(5)]
    assert all(hub.check(other) for other in others)
    assert not hub.check(again)


@pytest.mark.parametrize("pending", [None, "check", "stop"])
def test_sessions_from_before_a_restart_count(hub, pending):
    for number in range(4):
        hub.register(f"user{number}", pending=pending)
    hub.register("not-loaded-yet")
    hub.users.popitem()
    assert not hub.check(hub.register("new"))


def test_an_organization_limit_counts_every_team(hub):
    for number in range(19):
        hub.register(f"user{number}", team=OTHER, pending=None)
    assert [hub.check(hub.register(name)) for name in ("a", "b", "c")] == [True, False, False]


def test_a_launch_that_breaks_gives_its_place_back(hub):
    broken = hub.register("broken")
    broken.apply_launch = lambda launch, settings: 1 / 0
    with pytest.raises(ZeroDivisionError):
        hub.check(broken)
    assert all(hub.check(hub.register(f"user{number}")) for number in range(5))


def test_checking_and_taking_a_place_is_one_step(hub):
    assert not inspect.iscoroutinefunction(hub.apply)
    assert not asyncio.iscoroutine(hub.apply(hub.register("ana"), {"team": FRAUD, "pack": "data-science"}))


def test_only_the_scheduler_starts_an_accounts_session(hub):
    account = "job:retail-banking:fraud-analytics"
    spawner, started = hub.register(account), []
    spawner.name, spawner.apply_launch = "run-1", lambda launch, settings: started.append(launch)
    assert not hub.check(spawner)
    hub.apply = make_apply_user_options(hub.settings, lambda username, server: (FRAUD, "data-science", server))
    assert hub.check(spawner)
    assert (started[0].job, started[0].team.key, started[0].username) == ("run-1", FRAUD, account)
    # The session is recorded with this team, and the gateway goes by that.
    spawner.orm_spawner.user_options = {"team": OTHER, "pack": "data-science"}
    assert not hub.check(spawner)


def test_jobs_take_nobodys_place(hub):
    hub.apply = make_apply_user_options(hub.settings, lambda username, server: (FRAUD, "data-science", server))
    limit = hub.settings.team(FRAUD).max_sessions
    for number in range(limit):
        spawner = hub.register(f"job:retail-banking:fraud-analytics{number}")
        spawner.name = "run-1"
        assert hub.check(spawner)
    assert all(hub.check(hub.register(f"person{number}")) for number in range(limit))
    assert not hub.check(hub.register("one-too-many"))
