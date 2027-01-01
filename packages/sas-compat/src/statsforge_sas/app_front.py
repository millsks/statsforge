"""The door of a live app, in the session that runs it.

Browsers reach it at ``statsforge/app/<ticket>/...``. The hub says whether a ticket lets someone in, and is asked again
while they stay. What they get is sealed like a published page: it has no access to their sign-in, and can talk to
nothing but the app. The app itself sees no cookies, and doesn't learn who reads it.
"""

import asyncio
import re
import time

import requests
from jupyter_server.utils import url_path_join
from tornado import httpclient, web, websocket
from tornado.httputil import HTTPHeaders
from tornado.ioloop import PeriodicCallback

from .jobs import ask_hub

AGAIN = 20  # seconds until the hub is asked again about someone who is there
AWAY = 300  # seconds that people can stay while the hub doesn't answer
MOST = 20 << 20  # bytes in one message or upload
TICKET = r"([A-Za-z0-9.]{20,200})"
# About this connection only, or the reader's own. The app gets everything else.
OURS = {"connection", "keep-alive", "transfer-encoding", "upgrade", "te", "trailer", "proxy-authorization", "host"}
OURS |= {"cookie", "authorization", "content-length", "origin", "referer", "accept-encoding", "if-none-match"}
THEIRS = {"content-type", "content-disposition", "location", "content-language"}


def seal(origin: str, place: str) -> str:
    """The same as for a published page, and the app's own address. ``place`` ends with a slash."""
    here = f"{origin}{place}"
    live = re.sub("^http", "ws", here)
    return "; ".join(
        [
            "sandbox allow-scripts allow-downloads",
            "default-src 'none'",
            f"script-src {here} 'unsafe-inline' 'unsafe-eval' blob:",
            f"worker-src {here} blob:",
            f"style-src {here} 'unsafe-inline'",
            f"img-src {here} data: blob:",
            f"font-src {here} data:",
            f"media-src {here} data: blob:",
            f"connect-src {here} {live} data: blob:",
            "form-action 'none'",
            "base-uri 'none'",
            "frame-ancestors 'self'",
        ]
    )


class Door:
    def __init__(self, base: str, ask=ask_hub, clock=time.monotonic):
        self.base, self._ask, self.clock = base, ask, clock
        self.port, self.origin = 0, ""  # until the app runs
        self._known, self.inside = {}, set()  # ticket: when the hub last said yes, and the open connections

    def _question(self, ticket: str) -> bool | None:
        """None if the hub doesn't say."""
        try:
            answer = self._ask("POST", "own-app/admit", json={"ticket": ticket})
        except requests.RequestException:
            return None
        if answer.ok:
            return answer.json().get("welcome") is True
        return False if answer.status_code in (401, 403, 404) else None

    async def lets_in(self, ticket: str) -> bool:
        said = self._known.get(ticket)
        if said is not None and self.clock() - said < AGAIN:
            return True
        answer = await asyncio.to_thread(self._question, ticket)
        if answer:
            self._known[ticket] = self.clock()
            return True
        if answer is None and said is not None and self.clock() - said < AWAY:
            return True
        self._known.pop(ticket, None)
        return False

    async def look(self):
        """Ask again about everyone who is inside, and show out those who may not stay."""
        for ticket in {one.ticket for one in self.inside}:
            if not await self.lets_in(ticket):
                for one in [one for one in self.inside if one.ticket == ticket]:
                    one.close(1008, "You can't use this app any more.")
        self._known = {ticket: said for ticket, said in self._known.items() if self.clock() - said < AWAY}


class _Handler(web.RequestHandler):
    def initialize(self, door: Door):
        self.door = door

    def check_xsrf_cookie(self):
        pass  # the ticket is in the address, and cookies count for nothing here

    def to_app(self, scheme: str, ticket: str) -> str:
        # The raw path, because a decoded one can mean something else.
        path = self.request.path.partition(f"/app/{ticket}/")[2]
        query = f"?{self.request.query}" if self.request.query else ""
        return f"{scheme}://127.0.0.1:{self.door.port}/{path}{query}"

    def place(self, ticket: str) -> str:
        return url_path_join(self.door.base, "statsforge/app", ticket) + "/"

    def headers_for_app(self) -> HTTPHeaders:
        kept = HTTPHeaders()
        for name, value in self.request.headers.get_all():
            if name.lower() not in OURS and not name.lower().startswith(("sec-", "x-forwarded")):
                kept.add(name, value)
        return kept


class Page(_Handler):
    SUPPORTED_METHODS = ("GET", "HEAD", "POST")

    async def get(self, ticket, path):
        if not self.door.port or not await self.door.lets_in(ticket):
            raise web.HTTPError(404)
        about = {"method": self.request.method, "follow_redirects": False, "request_timeout": 300}
        if self.request.method == "POST":
            about["body"] = self.request.body
        request = httpclient.HTTPRequest(self.to_app("http", ticket), headers=self.headers_for_app(), **about)
        try:
            answer = await httpclient.AsyncHTTPClient().fetch(request, raise_error=False)
        except OSError:
            raise web.HTTPError(502) from None
        self.set_status(answer.code if answer.code != 599 else 504)
        for name, value in answer.headers.get_all():
            if name.lower() in THEIRS:
                own = name.lower() == "location" and value.startswith("/") and not value.startswith("//")
                self.set_header(name, self.place(ticket) + value.lstrip("/") if own else value)
        self.seal(ticket)
        self.finish(answer.body if self.request.method != "HEAD" else None)

    head = post = get

    def seal(self, ticket: str):
        self.set_header("Content-Security-Policy", seal(self.door.origin, self.place(ticket)))
        # A sealed page has no address of its own, so a browser counts its own files as someone else's.
        self.set_header("Access-Control-Allow-Origin", "*")
        # No "nosniff", because Panel sends the files for Altair charts without saying what they are.
        self.set_header("Referrer-Policy", "no-referrer")
        self.set_header("Cache-Control", "no-store")


class Live(_Handler, websocket.WebSocketHandler):
    """The connection through which a page and its app talk."""

    browser = app = None

    @property
    def max_message_size(self):
        return MOST

    def check_origin(self, origin):
        return True  # a sealed page has none, and the ticket says who it is

    def select_subprotocol(self, offered):
        return offered[0] if offered else None  # Bokeh's second one is a token

    async def get(self, ticket, path):
        if not self.door.port or not await self.door.lets_in(ticket):
            raise web.HTTPError(404)
        self.ticket, self._early = ticket, []
        given = self.request.headers.get("Sec-WebSocket-Protocol", "")
        address = httpclient.HTTPRequest(self.to_app("ws", ticket), headers=self.headers_for_app(), connect_timeout=20)
        try:
            self.app = await websocket.websocket_connect(
                address,
                subprotocols=[one.strip() for one in given.split(",") if one.strip()],
                max_message_size=MOST,
                on_message_callback=self.from_app,
            )
        except (OSError, httpclient.HTTPError, websocket.WebSocketError) as error:
            raise web.HTTPError(502) from error
        await super().get(ticket, path)

    def open(self, ticket, path):
        self.door.inside.add(self)
        for message in self._early:
            self.write_message(message, isinstance(message, bytes))
        self._early = None

    def from_app(self, message):
        if message is None:
            self.close()
        elif self._early is not None:
            self._early.append(message)
        else:
            try:
                self.write_message(message, isinstance(message, bytes))
            except websocket.WebSocketClosedError:
                self.app.close()

    async def on_message(self, message):
        try:
            await self.app.write_message(message, isinstance(message, bytes))
        except websocket.WebSocketClosedError:
            self.close()

    def on_close(self):
        self.door.inside.discard(self)
        if self.app:
            self.app.close()


def add_door(server) -> Door:
    """To the session's own web server, so it has the same address, certificate and way in."""
    door = Door(server.web_app.settings["base_url"])
    place = url_path_join(re.escape(door.base), "statsforge/app", TICKET)
    about = {"door": door}
    server.web_app.add_handlers(".*$", [(f"{place}/(.*ws)", Live, about), (f"{place}/(.*)", Page, about)])
    PeriodicCallback(door.look, AGAIN * 1000).start()
    return door
