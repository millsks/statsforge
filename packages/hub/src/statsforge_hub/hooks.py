"""Connect the launch rules to JupyterHub's spawner hooks."""

from html import escape

from jupyterhub import orm
from tornado import web

from . import audit
from .job_access import is_account
from .launch import LaunchDenied, available_teams, resolve_job, resolve_launch
from .pages import Reader


def _groups(spawner):
    return [group.name for group in spawner.user.groups]


def _has_a_place(session, users):
    """Whether a session that has started, or asked to, counts toward the limits.

    JupyterHub records a launch before it is checked, and for a while after it is refused. If those counted,
    launches that arrive together would refuse each other and leave places empty.
    """
    user = users[session.user_id] if session.user_id in users else None
    spawner = user.spawners[session.name] if user and session.name in user.spawners else None
    if spawner is None:
        return True
    server, admitted = getattr(spawner, "launch_decision", (None, False))
    if server is session.server:
        return admitted
    # Not decided yet. Sessions from before the hub restarted aren't starting, so they count.
    return spawner.pending != "spawn"


def _running_teams(spawner):
    """Teams of every other session that has a place."""
    users = spawner.user.settings["users"]
    others = spawner.db.query(orm.Spawner).filter(orm.Spawner.server_id.isnot(None))
    return [
        team
        for other in others
        if other is not spawner.orm_spawner
        and not is_account(other.user.name)  # jobs have a limit of their own
        and (team := (other.user_options or {}).get("team"))
        and _has_a_place(other, users)
    ]


def make_options_form(settings):
    def options_form(spawner):
        teams = available_teams(settings, _groups(spawner))
        if not teams:
            if Reader(frozenset(_groups(spawner))).only_reads:
                return "<p>You can open the pages that teams share with you, under Pages. You have no sessions.</p>"
            return "<p>Your teams aren't set up yet. Ask a Statsforge administrator to add them.</p>"
        rows = []
        for index, team in enumerate(teams):
            organization = settings.organizations[team.organization]
            options = "".join(
                f'<option value="{escape(name)}">{escape(settings.packs[name].title)}</option>'
                for name in organization.packs
            )
            key = escape(team.key)
            rows.append(
                f'<div class="form-group mb-3"><label>'
                f'<input type="radio" name="team" value="{key}" {"checked" if index == 0 else ""}> '
                f"<strong>{escape(team.title)}</strong>, {escape(organization.title)}</label>"
                f'<select class="form-control" name="pack:{key}" '
                f'aria-label="Pack for {escape(team.title)}">{options}</select></div>'
            )
        return "<h2>Choose a team for this session</h2>" + "".join(rows)

    return options_form


def options_from_form(form):
    team = form.get("team", [""])[0]
    return {"team": team, "pack": form.get(f"pack:{team}", [""])[0]}


def session_stopped(spawner):
    """JupyterHub calls this after a session has ended, for whatever reason. Jobs have a record of their own."""
    name, why = spawner.user.name, getattr(spawner, "stop_reason", "")
    spawner.stop_reason = ""
    _, began = getattr(spawner, "launch_decision", (None, True))  # JupyterHub also stops one that was refused
    if began and not is_account(name):
        actor = getattr(spawner, "stopped_by", audit.SYSTEM) if why else name
        team = (spawner.user_options or {}).get("team", "")
        audit.write("session.stop", actor, team, target=f"{name}/{spawner.name}", session=spawner.name, reason=why)


def make_apply_user_options(settings, expected_run=lambda username, server: None, job_name=lambda run: ""):
    """``expected_run`` gives the team and pack of a job that the scheduler is starting now."""

    def decide(spawner, user_options):
        name = spawner.user.name
        if is_account(name):
            run = expected_run(name, spawner.name)
            if not run or run[0] != (user_options or {}).get("team"):
                raise LaunchDenied("Only the scheduler can start this account's sessions.")
            return resolve_job(settings, name, _groups(spawner), *run)
        return resolve_launch(settings, name, _groups(spawner), user_options or {}, _running_teams(spawner))

    # JupyterHub calls this for every start, including ones made through its API. It must never wait for anything:
    # counting the sessions and taking a place have to happen in one step, or two launches could take the same one.
    def apply_user_options(spawner, user_options):
        server = spawner.orm_spawner.server
        spawner.launch_decision = (server, False)
        try:
            launch = decide(spawner, user_options)
        except LaunchDenied as denied:
            spawner.log.warning("Launch denied for %s: %s", spawner.user.name, denied)
            name, team = spawner.user.name, (user_options or {}).get("team")
            asked = str((user_options or {}).get("pack") or "")
            why = {"result": audit.REFUSED, "reason": str(denied), "session": spawner.name}
            audit.write("session.start", name, team if isinstance(team, str) else "", target=asked, **why)
            error = web.HTTPError(403, str(denied))
            error.jupyterhub_message = str(denied)
            raise error from None
        pack, session = f"{launch.pack.name}@{launch.pack.version}", spawner.name
        if launch.job:
            about = {"target": job_name(launch.job), "run": launch.job, "pack": pack}
            event = "app.start" if launch.app else "job.start"
            audit.write(event, launch.username, launch.team.key, session=session, **about)
        else:
            about = {"target": pack, "access": "write" if launch.can_write else "read"}
            audit.write("session.start", launch.username, launch.team.key, session=session, **about)
        spawner.apply_launch(launch, settings)
        spawner.launch_decision = (server, True)

    return apply_user_options
