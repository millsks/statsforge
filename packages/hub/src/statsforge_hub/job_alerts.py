"""Tell people by email when a scheduled job fails, is late, or works again.

An alert waits in the database until the mail server takes it, so a restart or an outage doesn't lose one. It never
holds a job's log or anything else that the job wrote. Data rules may hide that from the people who get the email.
"""

import asyncio
import json
import smtplib
import ssl
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from zoneinfo import ZoneInfo

from tornado.ioloop import PeriodicCallback

from .job_store import JobStore, now
from .settings import Email

FAILED, LATE, WORKS = "failed", "late", "works"
EMAIL = "email"  # the channel
QUIET_FOR = timedelta(days=1)  # a job that fails every five minutes sends one email a day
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


def write(alert: dict, sender: str, address: str) -> EmailMessage:
    """``address`` is where people open Statsforge."""
    about, kind = json.loads(alert["about"]), alert["kind"]
    zone = ZoneInfo(about["time_zone"] or "UTC")

    def local(moment):
        shown = datetime.fromisoformat(moment).replace(tzinfo=UTC).astimezone(zone)
        return f"{shown:%A, %B} {shown.day}, {shown:%Y at %H:%M %Z}"

    said = {FAILED: "failed", LATE: "is late", WORKS: "works again"}[kind]
    lines = [f"The job {alert['job_name']} of {about['title']} {said}.", ""]
    lines.append(f"Due: {local(about['due'])}")
    if kind == LATE:
        lines.append(f"It should have ended by {local(about['late_at'])}. {about['state']}")
    if about.get("ended"):
        lines.append(f"Ended: {local(about['ended'])}")
    if about.get("attempt", 1) > 1:
        lines.append(f"Attempts: {about['attempt']}")
    if kind == FAILED:
        lines.append(f"Why: {about['reason']}")
    lines += ["", f"For more, open a session for {about['title']} at {address} and run:", ""]
    lines += ["    from statsforge_sas import jobs", f'    jobs.log("{alert["run_id"]}")', ""]
    if kind != WORKS:
        lines.append(f"If it {'fails' if kind == FAILED else 'is late'} again, the next email comes in a day at most.")

    message = EmailMessage()
    message["Subject"] = f"[Statsforge] {alert['job_name']} {said} ({about['title']})"
    message["From"], message["To"] = sender, ", ".join(json.loads(alert["recipients"]))
    message["Date"] = format_datetime(alert["created"].replace(tzinfo=UTC))
    message["Message-ID"] = make_msgid(alert["id"], sender.rpartition("@")[2])  # the same if it is sent twice
    message["Auto-Submitted"] = "auto-generated"  # so that out-of-office replies don't come back
    message.set_content("\n".join(lines) + "\n")
    return message


class Mailer:
    def __init__(self, email: Email, store: JobStore, password: Callable[[], str], address: str, log):
        self.email, self.store, self.password, self.address, self.log = email, store, password, address, log
        self._sending, self._down = asyncio.Lock(), False

    def start(self):
        self._timer = PeriodicCallback(self.send, EVERY * 1000)
        self._timer.start()

    async def send(self):
        """Send whatever waits. Jobs go on meanwhile, because this can take a while when the server is slow."""
        if self._sending.locked():
            return
        async with self._sending:
            try:
                if waiting := self.store.alerts(EMAIL):
                    await asyncio.to_thread(self._send, waiting)
            except Exception:
                self.log.exception("Alerts about jobs had a problem, and will be tried again")

    def _send(self, waiting: list[dict]):
        for alert in [alert for alert in waiting if now() - alert["created"] > GIVE_UP]:
            self.log.error("Gave up on an email about the job %s of %s", alert["job_name"], alert["team"])
            self.store.alert_done(alert["id"], problem="The mail server didn't take it for a day.")
            waiting.remove(alert)
        if not waiting:
            return
        try:
            server = connect(self.email, self.password)
        except Exception as error:  # including a missing password, which someone may be about to add
            if not self._down:
                self.log.error("Can't send email about jobs, and will keep trying: %s", error)
            self._down = True
            return
        self._down = False
        with server:
            for alert in waiting:
                try:
                    message = write(alert, self.email.sender, self.address)
                except Exception as error:  # it would never work, and mustn't hold up the others
                    self._refused(alert, f"it couldn't be written: {error}")
                    continue
                try:
                    refused = server.send_message(message)
                except smtplib.SMTPResponseException as error:
                    if error.smtp_code < 500:
                        return  # not now, so later
                    self._refused(alert, f"{error.smtp_code} {error.smtp_error!r}")
                except smtplib.SMTPRecipientsRefused as error:
                    if any(code < 500 for code, _ in error.recipients.values()):
                        return
                    self._refused(alert, f"no such recipients: {', '.join(sorted(error.recipients))}")
                except OSError as error:  # the connection is gone, so the rest waits
                    self.log.warning("Lost the mail server, and will try again: %s", error)
                    return
                else:
                    if refused:
                        self.log.warning("The mail server refused %s", ", ".join(sorted(refused)))
                    self.store.alert_done(alert["id"])
                    about = {"event": "job-alert", "team": alert["team"], "job": alert["job_name"]}
                    self.log.info("audit %s", json.dumps(about | {"run": alert["run_id"], "kind": alert["kind"]}))

    def _refused(self, alert: dict, why: str):
        self.log.error("The mail server refused an email about %s of %s: %s", alert["job_name"], alert["team"], why)
        self.store.alert_done(alert["id"], problem=why[:500])
