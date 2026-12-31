"""Tell people when a scheduled job fails, is late, or works again: by email, in Teams or Slack, or through a service.

An alert waits in the database until the other side takes it, so a restart or an outage doesn't lose one. It never
holds a job's log or anything else that the job wrote. Data rules may hide that from the people who hear.
"""

import asyncio
import json
import os
import re
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from zoneinfo import ZoneInfo

from tornado.ioloop import PeriodicCallback

from . import audit
from .job_store import JobStore, now
from .secretfiles import SecretError, SecretFiles
from .settings import Channel, Email, Settings, safe_address

FAILED, LATE, WORKS, TEST = "failed", "late", "works", "test"
SAID = {FAILED: "failed", LATE: "is late", WORKS: "works again"}
EMAIL = "email"  # the channel
QUIET_FOR = timedelta(days=1)  # a job that fails every five minutes says so once a day
EVERY = 15  # seconds between looks
GIVE_UP = timedelta(days=1)


def connect(email: Email, password: Callable[[], str]) -> smtplib.SMTP:
    """Open a connection and sign in, if the server wants that. The check before a deployment uses it too."""
    tls = ssl.create_default_context(cafile=email.ca_file or None)
    if email.security == "tls":
        server = smtplib.SMTP_SSL(email.server, email.port, timeout=30, context=tls)
    else:
        server = smtplib.SMTP(email.server, email.port, timeout=30)
    try:
        if email.security == "starttls":
            server.starttls(context=tls)  # it stops here if the server can't, or isn't who it says it is
        if email.username:
            server.login(email.username, password())
    except BaseException:
        server.close()
        raise
    return server


@dataclass(frozen=True)
class Message:
    """What to say, in any form. ``facts`` are names with values."""

    title: str
    facts: tuple[tuple[str, str], ...]
    command: str = ""  # shows the log
    where: str = ""
    note: str = ""

    def text(self) -> str:
        lines = [self.title + ".", "", *(f"{name}: {value}" for name, value in self.facts)]
        if self.command:
            lines += ["", self.where, "", "    from statsforge_sas import jobs", f"    {self.command}"]
        return "\n".join([*lines, *(["", self.note] if self.note else [])]) + "\n"


def describe(alert: dict, address: str) -> Message:
    """``address`` is where people open Statsforge."""
    about, kind = json.loads(alert["about"]), alert["kind"]
    title = about["title"]
    if kind == TEST:
        return Message(f"This is a test from Statsforge, for {title}", (("Asked by", about["asked_by"]),))
    zone = ZoneInfo(about["time_zone"] or "UTC")

    def local(moment):
        shown = datetime.fromisoformat(moment).replace(tzinfo=UTC).astimezone(zone)
        return f"{shown:%A, %B} {shown.day}, {shown:%Y at %H:%M %Z}"

    facts = [("Due", local(about["due"]))]
    if kind == LATE:
        facts += [("Expected by", local(about["late_at"])), ("Now", about["state"])]
    if about.get("ended"):
        facts.append(("Ended", local(about["ended"])))
    if about.get("attempt", 1) > 1:
        facts.append(("Attempts", str(about["attempt"])))
    if kind == FAILED:
        facts.append(("Why", about["reason"]))
        if about.get("followers"):
            facts.append(("Not started because of this", ", ".join(about["followers"])))
    note = f"If it {'fails' if kind == FAILED else 'is late'} again, you'll hear about it once a day at most."
    return Message(
        f"The job {alert['job_name']} of {title} {SAID[kind]}",
        tuple(facts),
        f'jobs.log("{alert["run_id"]}")',
        f"For more, open a session for {title} at {address} and run:",
        "" if kind == WORKS else note,
    )


# --- Email -------------------------------------------------------------------------------


def write(alert: dict, sender: str, address: str) -> EmailMessage:
    about = json.loads(alert["about"])
    message = EmailMessage()
    subject = "This is a test" if alert["kind"] == TEST else f"{alert['job_name']} {SAID[alert['kind']]}"
    message["Subject"] = f"[Statsforge] {subject} ({about['title']})"
    message["From"], message["To"] = sender, ", ".join(json.loads(alert["recipients"]))
    message["Date"] = format_datetime(alert["created"].replace(tzinfo=UTC))
    message["Message-ID"] = make_msgid(alert["id"], sender.rpartition("@")[2])  # the same if it is sent twice
    message["Auto-Submitted"] = "auto-generated"  # so that out-of-office replies don't come back
    message.set_content(describe(alert, address).text())
    return message


# --- Teams, Slack and other services -----------------------------------------------------


def for_slack(message: Message) -> dict:
    """Plain text wherever it can be, so nothing in a name turns into a link or mentions anyone."""

    def plain(text):
        return {"type": "plain_text", "text": text[:2900], "emoji": False}

    blocks = [{"type": "header", "text": plain(message.title[:150])}]
    blocks.append({"type": "section", "text": plain("\n".join(f"{name}: {value}" for name, value in message.facts))})
    if message.command:
        blocks.append({"type": "section", "text": plain(message.where)})
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"```{message.command}```"}})
    if message.note:
        blocks.append({"type": "context", "elements": [plain(message.note)]})
    title = message.title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return {"text": title, "blocks": blocks}


def for_teams(message: Message) -> dict:
    """An Adaptive Card, which the Workflows app in Teams posts. The older connectors are gone."""

    def text(content, **options):
        return {"type": "TextBlock", "text": content, "wrap": True, **options}

    body = [text(message.title, weight="Bolder", size="Medium")]
    body.append({"type": "FactSet", "facts": [{"title": name, "value": value} for name, value in message.facts]})
    if message.command:
        body += [text(message.where), text(message.command, fontType="Monospace")]
    if message.note:
        body.append(text(message.note, isSubtle=True))
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4"}
    content_type = "application/vnd.microsoft.card.adaptive"
    return {"type": "message", "attachments": [{"contentType": content_type, "content": card | {"body": body}}]}


def fill(template, words: dict):
    """Put values where a template names them, such as ``{job}``. Everything else stays as it is."""
    if isinstance(template, dict):
        return {name: fill(value, words) for name, value in template.items()}
    if isinstance(template, list):
        return [fill(value, words) for value in template]
    if isinstance(template, str):  # in one go, so that a value can't name another one, such as the secret
        return re.sub(r"\{(\w+)\}", lambda found: str(words.get(found[1], found[0])), template)
    return template


def for_service(channel: Channel, alert: dict, message: Message) -> tuple[dict, dict]:
    """What to send, and the words that it can use."""
    about = json.loads(alert["about"])
    usual = {
        "event": alert["kind"],
        "title": message.title,
        "team": alert["team"],
        "job": alert["job_name"],
        "run": alert["run_id"],
        "due": f"{about['due']}Z" if about.get("due") else "",
        "reason": about.get("reason", "") if alert["kind"] == FAILED else "",
        "text": message.text(),
    }
    template = (alert["kind"] == WORKS and channel.body_works) or channel.body
    return (template, usual) if template else (usual, usual)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Another address would get the secret too."""

    def redirect_request(self, *_):
        return None


def request(channel: Channel, alert: dict, address: str, secret: str) -> urllib.request.Request:
    message, headers = describe(alert, address), {}
    if channel.kind == "api":
        body, words = for_service(channel, alert, message)
        words = words | {"secret": secret}
        body, headers = fill(body, words) if body is not None else {}, fill(channel.headers, words)
        url = channel.url
    else:
        body, url = {"teams": for_teams, "slack": for_slack}[channel.kind](message), secret
    if not safe_address(url):
        raise ValueError("its address has to start with https://")
    headers = {"Content-Type": "application/json", "User-Agent": "Statsforge", **headers}
    return urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")  # noqa: S310


def post(channel: Channel, wanted: urllib.request.Request):
    tls = ssl.create_default_context(cafile=channel.ca_file or None)
    opener = urllib.request.build_opener(_NoRedirects, urllib.request.HTTPSHandler(context=tls))
    with opener.open(wanted, timeout=30) as answer:
        answer.read(1000)


# --- Sending -----------------------------------------------------------------------------


class Later(Exception):
    """It didn't work now, and may work later. The rest waits too."""


class _Sender:
    """One for each way of telling people, so that one that is down doesn't hold up the others."""

    def __init__(self, name: str, store: JobStore, secret: Callable[[], str], address: str, log):
        self.name, self.store, self.secret, self.address, self.log = name, store, secret, address, log
        self._sending, self._down = asyncio.Lock(), False

    def start(self):
        self._timer = PeriodicCallback(self.send, EVERY * 1000)
        self._timer.start()

    def stop(self):
        self._timer.stop()

    async def send(self):
        """Send whatever waits. Jobs go on meanwhile, because this can take a while when the other side is slow."""
        if self._sending.locked():
            return
        async with self._sending:
            try:
                if waiting := self.store.alerts(self.name):
                    await asyncio.to_thread(self._send_all, waiting)
            except Exception:
                self.log.exception("Alerts through %s had a problem, and will be tried again", self.name)

    def _send_all(self, waiting: list[dict]):
        for alert in [alert for alert in waiting if now() - alert["created"] > GIVE_UP]:
            self.refused(alert, "it couldn't be delivered for a day")
            waiting.remove(alert)
        if not waiting:
            return
        try:
            self.deliver(waiting)
        except Later as why:
            if not self._down:
                self.log.error("Alerts through %s have to wait: %s", self.name, why)
            self._down = True
        else:
            self._down = False

    def deliver(self, waiting: list[dict]):
        raise NotImplementedError

    def sent(self, alert: dict):
        self.store.alert_done(alert["id"])
        self._audit(alert)

    def refused(self, alert: dict, why: str):
        about = alert["job_name"] or "a test"
        self.log.error("An alert about %s of %s didn't go out through %s: %s", about, alert["team"], self.name, why)
        self.store.alert_done(alert["id"], problem=why[:500])
        self._audit(alert, result=audit.FAILED, reason=why)

    def _audit(self, alert: dict, **more):
        about = {"target": alert["job_name"], "run": alert["run_id"], "kind": alert["kind"], "channel": self.name}
        audit.write("job.alert", audit.SYSTEM, alert["team"], **about, **more)


class Mailer(_Sender):
    def __init__(self, email: Email, *arguments):
        super().__init__(EMAIL, *arguments)
        self.email = email

    def deliver(self, waiting):
        try:
            server = connect(self.email, self.secret)
        except Exception as error:  # including a missing password, which someone may be about to add
            raise Later(error) from error
        with server:
            for alert in waiting:
                try:
                    message = write(alert, self.email.sender, self.address)
                except Exception as error:  # it would never work, and mustn't hold up the others
                    self.refused(alert, f"it couldn't be written: {error}")
                    continue
                try:
                    unknown = server.send_message(message)
                except smtplib.SMTPResponseException as error:
                    if error.smtp_code < 500:
                        raise Later(error) from error
                    self.refused(alert, f"{error.smtp_code} {error.smtp_error!r}")
                except smtplib.SMTPRecipientsRefused as error:
                    if any(code < 500 for code, _ in error.recipients.values()):
                        raise Later(error) from error
                    self.refused(alert, f"no such recipients: {', '.join(sorted(error.recipients))}")
                except OSError as error:
                    raise Later(error) from error
                else:
                    if unknown:
                        self.log.warning("The mail server refused %s", ", ".join(sorted(unknown)))
                    self.sent(alert)


class Poster(_Sender):
    """For Teams, Slack and other services."""

    def __init__(self, channel: Channel, *arguments):
        super().__init__(channel.name, *arguments)
        self.channel = channel

    def deliver(self, waiting):
        for number, alert in enumerate(waiting):
            if number:
                time.sleep(1)  # as fast as Slack allows
            try:
                secret = self.secret() if self.channel.needs_secret else ""
                wanted = request(self.channel, alert, self.address, secret)
            except (SecretError, ValueError) as error:
                raise Later(error) from error
            try:
                post(self.channel, wanted)
            except urllib.error.HTTPError as error:
                # It understood, and will never like this one. Anything else may be a mistake that someone corrects.
                if error.code not in (400, 413, 422):
                    raise Later(f"it answered {error.code}") from error
                self.refused(alert, f"it answered {error.code} {error.read(200)!r}")
            except OSError as error:
                raise Later(getattr(error, "reason", error)) from error
            else:
                self.sent(alert)


ALERT_SECRETS = "STATSFORGE_ALERT_SECRETS"  # names the folder with a secret for each channel


def channel_secrets() -> SecretFiles:
    return SecretFiles(os.environ.get(ALERT_SECRETS, "/etc/statsforge-alerts"))


def senders(settings: Settings, secrets: SecretFiles, store: JobStore, address: str, log) -> list[_Sender]:
    ours = channel_secrets()
    found = [
        Poster(channel, store, lambda name=channel.name: ours.get(name), address, log)
        for channel in settings.channels.values()
    ]
    if settings.email:
        found.append(Mailer(settings.email, store, lambda: secrets.get("email-password"), address, log))
    return found
