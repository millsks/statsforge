"""A tiny mail server for local development. It keeps every email as a file, and sends nothing anywhere."""

import contextlib
import ssl
import time
from pathlib import Path

from tornado.iostream import StreamClosedError
from tornado.tcpserver import TCPServer


class MailServer(TCPServer):
    def __init__(self, folder: Path, tls: ssl.SSLContext | None = None, sign_in: str = "", refuse: dict | None = None):
        """``refuse`` gives an address and the answer that it gets, to see what the hub does with one."""
        super().__init__()
        self.folder, self.tls, self.sign_in, self.refuse = folder, tls, sign_in, refuse or {}

    async def handle_stream(self, stream, address):
        with contextlib.suppress(StreamClosedError):
            await self._talk(stream)

    async def _talk(self, stream):
        async def say(text):
            await stream.write(f"{text}\r\n".encode())

        recipients, encrypted, known = [], False, not self.sign_in
        await say("220 Statsforge development mail")
        while True:
            line = (await stream.read_until(b"\r\n")).decode().strip()
            command, _, rest = line.partition(" ")
            command = command.upper()
            if command in ("EHLO", "HELO"):
                offers = ["STARTTLS"] if self.tls and not encrypted else ["AUTH PLAIN"] if self.sign_in else []
                await say("\r\n".join(["250-here", *(f"250-{offer}" for offer in offers), "250 8BITMIME"]))
            elif command == "STARTTLS" and self.tls:
                await say("220 go ahead")
                stream, encrypted = await stream.start_tls(True, self.tls), True
            elif command == "AUTH":
                known = rest.partition(" ")[2] == self.sign_in
                await say("235 welcome" if known else "535 wrong name or password")
            elif command == "MAIL":
                recipients = []
                await say("250 ok" if known else "530 sign in first")
            elif command == "RCPT":
                address = rest.partition("<")[2].partition(">")[0]
                answer = self.refuse.get(address, "250 ok")
                recipients += [address] if answer.startswith("250") else []
                await say(answer)
            elif command == "DATA":
                await say("354 go on")
                content = (await stream.read_until(b"\r\n.\r\n"))[:-3].replace(b"\r\n", b"\n")
                self.folder.mkdir(parents=True, exist_ok=True)
                (self.folder / f"{time.time_ns()}.eml").write_bytes(content)
                await say("250 kept")
            elif command == "QUIT":
                await say("221 bye")
                stream.close()
                return
            else:
                await say("250 ok")


def serve(port: int, folder: Path) -> MailServer:
    server = MailServer(folder)
    server.listen(port, address="127.0.0.1")
    return server
